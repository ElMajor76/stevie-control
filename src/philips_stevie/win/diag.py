"""Diagnostic Bluetooth en LECTURE SEULE : ``python -m philips_stevie.win.diag``.

Scan, connexion, MTU, lecture de l'état et des versions, puis cycles de connexion.
Aucun réglage n'est envoyé : seules les requêtes de lecture et l'identification du PC
(``connect_access``, exigée par la platine) sont écrites. La configuration n'est pas modifiée.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import platform
import re
import sys
import threading
import time
from typing import Any, Callable

from ..config import CONFIG_PATH, saved_language
from ..i18n import _, ngettext, setup
from ..protocol import (
    Packet,
    cmd_connect_access,
    cmd_get_all_fw_version,
    cmd_get_fw_version,
    cmd_get_system_value2,
    cmd_get_system_value3,
    cmd_get_system_value4,
    decode_system_state,
    parse_event,
)
from .ble import BluetoothUnavailableError, StevieBleakClient, error_text
from .cli import make_output_safe

# (type d'événement attendu, requête de lecture)
READS: tuple[tuple[str, bytes], ...] = (
    ("sys2", cmd_get_system_value2()),
    ("sys3", cmd_get_system_value3()),
    ("sys4", cmd_get_system_value4()),
    ("fw_version", cmd_get_all_fw_version()),
    ("fw_short_version", cmd_get_fw_version()),
)
READ_TIMEOUT_S = 3.0


class Redactor:
    """Masque les adresses Bluetooth, celles de la platine comme celle du PC."""

    MASK = "XX:XX:XX:XX:XX:XX"
    # Aussi dans un identifiant Windows, « BluetoothLE#BluetoothLE02:00:…-02:00:… ».
    SEPARATED = re.compile(r"[0-9a-f]{2}(?:[:_-][0-9a-f]{2}){5}", re.I)
    COMPACT = re.compile(r"(?<![0-9a-z])(?:0x)?[0-9a-f]{12}(?![0-9a-z])", re.I)

    def __init__(self) -> None:
        self._known: set[str] = set()

    def add(self, address: str | None) -> None:
        """Retient une adresse, pour la reconnaître même sans séparateur, à l'envers ou en décimal."""
        digits = re.sub(r"[^0-9a-f]", "", (address or "").lower())
        if len(digits) == 12:
            swapped = bytes.fromhex(digits)[::-1].hex()  # ordre des octets dans une trame
            self._known |= {digits, swapped, str(int(digits, 16))}

    def text(self, value: str) -> str:
        value = self.SEPARATED.sub(self.MASK, value)
        for known in self._known:
            value = re.sub(known, self.MASK, value, flags=re.I)
        return self.COMPACT.sub(self.MASK, value)

    def apply(self, value: Any) -> Any:
        """Copie du rapport, masquée partout, clés comprises."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {self.apply(key): self.apply(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.apply(item) for item in value]
        return value


class Probe:
    """Client et événements reçus pendant le diagnostic."""

    def __init__(self, make_client: Callable[..., Any]) -> None:
        self._cond = threading.Condition()
        self.events: dict[str, dict] = {}
        self.lost = 0
        self.client = make_client(on_packet=self._on_packet, on_disconnect=self._on_disconnect)

    def _on_packet(self, pkt: Packet) -> None:
        event = parse_event(pkt) if pkt.checksum_ok else None
        if event:
            with self._cond:
                self.events[event["type"]] = event
                self._cond.notify_all()

    def _on_disconnect(self) -> None:
        with self._cond:
            self.lost += 1
            self._cond.notify_all()

    def request(self, kind: str, frame: bytes) -> dict:
        """Envoie une lecture et attend sa réponse ; renvoie l'événement et le délai."""
        with self._cond:
            self.events.pop(kind, None)
            lost = self.lost
        start = time.monotonic()
        self.client.write(frame)
        written = time.monotonic()
        with self._cond:
            self._cond.wait_for(lambda: kind in self.events or self.lost != lost, READ_TIMEOUT_S)
            event = self.events.get(kind)
        if event is None:
            raise RuntimeError(_("connection lost") if self.lost != lost else _("no answer"))
        return {"event": event, "write_s": round(written - start, 3), "reply_s": round(time.monotonic() - start, 3)}


def _attempts(client: Any) -> list[dict]:
    return [{"phase": a.phase, "duration_s": a.duration_s, "error": a.error} for a in client.attempt_log]


def _connect(client: Any, mac: str | None) -> dict:
    start = time.monotonic()
    result: dict[str, Any] = {"ok": False}
    try:
        result["name"], result["mac"] = client.connect_sync(mac)
        result["ok"] = True
        result["mtu"] = client.mtu
    except Exception as exc:
        result["error"] = error_text(exc)
        result["unavailable"] = isinstance(exc, BluetoothUnavailableError)
    result["duration_s"] = round(time.monotonic() - start, 3)
    result["attempts"] = _attempts(client)
    return result


def _disconnect(client: Any) -> dict:
    start = time.monotonic()
    ok = client.disconnect_sync(10.0)
    return {"ok": ok, "duration_s": round(time.monotonic() - start, 3)}


def _saved_identity(path: Path) -> tuple[str, str | None]:
    """Identifiant et adresse mémorisés, lus sans créer ni modifier la configuration."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return str(data.get("device_id") or "pc-diagnostic"), data.get("last_mac") or None
    except (OSError, ValueError, AttributeError):
        return "pc-diagnostic", None


def _read_state(probe: Probe, device_id: str, say: Callable[[str], None]) -> dict:
    reads: dict[str, Any] = {}
    raw: dict[str, bytes] = {}
    for kind, frame in (("connect_access", cmd_connect_access(device_id)), *READS):
        try:
            answer = probe.request(kind, frame)
        except Exception as exc:
            reads[kind] = {"ok": False, "error": error_text(exc)}
            say(f"  {kind:<17}: " + _("FAILED, {error}").format(error=error_text(exc)))
        else:
            event = answer.pop("event")
            detail: Any = event.get("version", event.get("code"))
            if "raw" in event:
                raw[kind] = event["raw"]
                size = len(event["raw"])
                detail = ngettext("{count} byte", "{count} bytes", size).format(count=size)
            reads[kind] = {"ok": True, "value": detail, **answer}
            shown = str(detail).replace("\n", " • ")
            say(
                f"  {kind:<17}: "
                + _("{value} (write {write} s, answer {answer} s)").format(
                    value=shown, write=answer["write_s"], answer=answer["reply_s"]
                )
            )
        time.sleep(0.08)
    state = decode_system_state(raw.get("sys2"), raw.get("sys3"), raw.get("sys4")) if raw else {}
    return {
        "reads": reads,
        "raw": {kind: value.hex() for kind, value in raw.items()},
        "state": {key: state.get(key) for key in ("volume", "volume_max", "mute", "src_current", "bass_db", "treble_db")},
    }


def _summary(cycles: list[dict]) -> dict:
    """Taux d'échec par cycle, et par tentative (un cycle réussi peut en cacher de ratées)."""
    attempts = [a for c in cycles for a in c["connect"]["attempts"]]
    failed = [a for a in attempts if a["error"]]
    durations = sorted(c["connect"]["duration_s"] for c in cycles if c["connect"]["ok"])
    errors: dict[str, int] = {}
    for attempt in failed:
        errors[attempt["error"]] = errors.get(attempt["error"], 0) + 1
    return {
        "cycles": len(cycles),
        "cycles_failed": sum(not c["connect"]["ok"] for c in cycles),
        "disconnects_failed": sum(not c["disconnect"]["ok"] for c in cycles),
        "attempts": len(attempts),
        "attempts_failed": len(failed),
        "errors": errors,
        "connect_s": {"min": durations[0], "median": durations[len(durations) // 2], "max": durations[-1]}
        if durations else None,
    }


def diagnose(
    args: argparse.Namespace,
    say: Callable[[str], None],
    make_client: Callable[..., Any] = StevieBleakClient,
    config_path: Path = CONFIG_PATH,
) -> dict:
    """Exécute le diagnostic et renvoie le rapport ; ``ok`` y résume le résultat."""
    redactor = Redactor()
    if not args.redact:
        return _diagnose(args, say, make_client, config_path, redactor)
    report = _diagnose(args, lambda text: say(redactor.text(text)), make_client, config_path, redactor)
    return redactor.apply(report)


def _diagnose(
    args: argparse.Namespace,
    say: Callable[[str], None],
    make_client: Callable[..., Any],
    config_path: Path,
    redactor: Redactor,
) -> dict:
    device_id, saved_mac = _saved_identity(config_path)
    mac = args.mac or saved_mac
    redactor.add(args.mac)
    redactor.add(saved_mac)
    report: dict[str, Any] = {
        "date": datetime.now().astimezone().isoformat(timespec="seconds"),
        "system": platform.platform(),
        "python": platform.python_version(),
        "ok": False,
    }
    say(
        _("Bluetooth diagnostics (read only): {date}, {system}").format(date=report["date"], system=report["system"])
    )
    probe = Probe(make_client)
    client = probe.client
    try:
        start = time.monotonic()
        try:
            devices = client.scan_sync(args.scan)
        except Exception as exc:
            report["scan"] = {"ok": False, "error": error_text(exc), "duration_s": round(time.monotonic() - start, 3)}
            say(_("Adapter or search: FAILED, {error}").format(error=error_text(exc)))
            if isinstance(exc, BluetoothUnavailableError):
                return report
            devices = []
        else:
            matches = [d for d in devices if d.is_philips_match]
            for d in matches:
                redactor.add(d.address)
            report["scan"] = {
                "ok": True,
                "duration_s": round(time.monotonic() - start, 3),
                # Les appareils des voisins ne figurent que par leur nombre.
                "devices_seen": len(devices),
                "matches": [
                    {"name": d.name, "mac": d.address, "address_type": d.address_type, "rssi": d.rssi} for d in matches
                ],
            }
            say(
                ngettext(
                    "Adapter: present. {duration} s scan: {count} device seen.",
                    "Adapter: present. {duration} s scan: {count} devices seen.",
                    len(devices),
                ).format(duration=f"{args.scan:g}", count=len(devices))
            )
            for d in matches:
                kind = d.address_type or _("unknown")
                say(
                    "  "
                    + _("{name} [{address}], address type: {type}, {rssi} dBm").format(
                        name=d.display_name, address=d.address, type=kind, rssi=d.rssi
                    )
                )
            if not matches:
                say("  " + _("No Philips turntable among them (off, in standby or already connected elsewhere?)"))

        report["connect"] = first = _connect(client, mac)
        redactor.add(first.get("mac"))
        for a in first["attempts"]:
            say(
                "  "
                + _("Attempt “{name}”: {result} ({duration} s)").format(
                    name=a["phase"], result=a["error"] or _("succeeded"), duration=a["duration_s"]
                )
            )
        if not first["ok"]:
            say(
                _("Connection: FAILED after {duration} s, {error}").format(
                    duration=first["duration_s"], error=first["error"]
                )
            )
            return report
        mac = first["mac"]
        say(
            _("Connection: {name} [{address}] in {duration} s, MTU {mtu}").format(
                name=first["name"], address=mac, duration=first["duration_s"], mtu=first["mtu"]
            )
        )
        report.update(_read_state(probe, device_id, say))
        report["mtu_after_reads"] = client.mtu
        report["disconnect"] = _disconnect(client)
        closed = (
            _("Disconnection: succeeded in {duration} s, final MTU {mtu}")
            if report["disconnect"]["ok"]
            else _("Disconnection: TIMED OUT after {duration} s, final MTU {mtu}")
        )
        say(closed.format(duration=report["disconnect"]["duration_s"], mtu=report["mtu_after_reads"]))

        cycles: list[dict] = []
        report["cycles"] = cycles
        for number in range(1, args.cycles + 1):
            time.sleep(args.pause)
            cycle: dict[str, Any] = {"connect": _connect(client, None if args.scan_each else mac)}
            if cycle["connect"]["ok"]:
                try:
                    # Une liaison « ouverte » n'est utile que si la platine y répond.
                    cycle["reply_s"] = probe.request(*READS[0])["reply_s"]
                except Exception as exc:
                    cycle["read_error"] = error_text(exc)
            cycle["disconnect"] = _disconnect(client)
            cycles.append(cycle)
            conn = cycle["connect"]
            count = len(conn["attempts"])
            done = (
                ngettext(
                    "Cycle {number}/{total}: succeeded in {duration} s, {count} attempt",
                    "Cycle {number}/{total}: succeeded in {duration} s, {count} attempts",
                    count,
                )
                if conn["ok"]
                else ngettext(
                    "Cycle {number}/{total}: FAILED after {duration} s, {count} attempt: {error}",
                    "Cycle {number}/{total}: FAILED after {duration} s, {count} attempts: {error}",
                    count,
                )
            )
            say("  " + done.format(
                number=number, total=args.cycles, duration=conn["duration_s"], count=count, error=conn.get("error")
            ))
            if "read_error" in cycle:
                say("    " + _("Read: FAILED, {error}").format(error=cycle["read_error"]))
        report["summary"] = total = _summary(cycles)
        report["unexpected_disconnects"] = probe.lost
        if cycles:
            say(_("Failed cycles: {failed}/{total}").format(failed=total["cycles_failed"], total=total["cycles"]))
            say(_("Failed attempts: {failed}/{total}").format(failed=total["attempts_failed"], total=total["attempts"]))
            say(_("Unexpected disconnections: {count}").format(count=probe.lost))
            if total["connect_s"]:
                say(_("Connection time: {min} s min., {median} s median, {max} s max.").format(**total["connect_s"]))
            for text, count in total["errors"].items():
                say(f"  {count} × {text}")
        report["ok"] = (
            all(r["ok"] for r in report["reads"].values())
            and report["disconnect"]["ok"]
            and not probe.lost
            and not total["cycles_failed"]
            and not total["disconnects_failed"]
            and not any("read_error" in c for c in cycles)
        )
        return report
    finally:
        client.close()


def main(argv: list[str] | None = None) -> int:
    make_output_safe()
    setup(saved_language())
    parser = argparse.ArgumentParser(
        prog="python -m philips_stevie.win.diag",
        description=_("Bluetooth diagnostics of the turntable, read only (no setting is changed)."),
    )
    parser.add_argument("--cycles", type=int, default=20, help=_("Connection/disconnection cycles (default: 20)"))
    parser.add_argument("--scan", type=float, default=8.0, help=_("Length of the first scan in seconds (default: 8)"))
    parser.add_argument("--pause", type=float, default=1.0, help=_("Pause between two cycles in seconds (default: 1)"))
    parser.add_argument("--mac", default=None, help=_("Address to try first (otherwise the saved one)"))
    parser.add_argument("--scan-each", action="store_true", help=_("Scan again at each cycle, without the saved address"))
    parser.add_argument("--json", type=Path, default=None, metavar="FILE", help=_("Also write the report in JSON format"))
    parser.add_argument("--redact", action="store_true", help=_("Hide Bluetooth addresses in the report"))
    args = parser.parse_args(argv)
    for name, value, valid, allowed in (
        ("--cycles", args.cycles, args.cycles >= 0, ">= 0"),
        ("--scan", args.scan, args.scan > 0, "> 0"),
        ("--pause", args.pause, args.pause >= 0, ">= 0"),
    ):
        if not valid or not math.isfinite(value):
            parser.error(_("Invalid value for {command} (choices: {choices}).").format(command=name, choices=allowed))
    try:
        report = diagnose(args, lambda text: print(text, flush=True))
    except KeyboardInterrupt:
        print(_("Interrupted."), file=sys.stderr)
        return 130
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.json is not None:
        args.json.write_text(text + "\n", encoding="utf-8")
        print(_("JSON report: {path}").format(path=args.json))
    else:
        print(text)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
