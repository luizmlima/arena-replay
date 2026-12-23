"""Supervise independent FFmpeg recorders for four local RTSP streams."""

from __future__ import annotations

import argparse
import fcntl
import logging
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from contextlib import ExitStack
from datetime import UTC, datetime, time as wall_time
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from recorder.storage_lock import StorageBusy, storage_lock
from recorder.settings import load_settings
from recorder.health import publish
from recorder.deployment import StorageUnavailable, require_recordings_mount, require_recording_capacity

LOG = logging.getLogger(__name__)
COURTS = tuple(f"court{i:02d}" for i in range(1, 5))
ARENA_ZONE = ZoneInfo("America/Fortaleza")


def new_session(root: Path, court: str) -> Path:
    now = datetime.now(UTC)
    day = now.astimezone(ARENA_ZONE).date().isoformat()
    session = root / court / day / f"{now:%Y%m%dT%H%M%S.%fZ}-{uuid4().hex[:8]}"
    session.mkdir(parents=True, exist_ok=False)
    return session


def ffmpeg_command(url: str, session: Path, segment_seconds: int) -> list[str]:
    if segment_seconds < 1:
        raise ValueError("segment_seconds must be positive")
    return [
        "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "warning",
        "-rtsp_transport", "tcp", "-timeout", "5000000", "-i", url,
        "-map", "0:v:0", "-an", "-c:v", "copy",
        "-f", "segment", "-segment_format", "mpegts",
        "-segment_time", str(segment_seconds), "-reset_timestamps", "1",
        "-segment_list", str(session / "segments.csv"),
        "-segment_list_type", "csv", "-segment_list_size", "0",
        str(session / "%06d.ts"),
    ]


@dataclass
class Camera:
    court: str
    url: str
    process: subprocess.Popen | None = None
    retry_at: float = 0.0

    session: Path | None = None
    state: str = "connecting"
    last_progress: float = 0.0
    manifest_size: int = 0
    terminate_at: float | None = None

    def tick(self, root: Path, segment_seconds: int, retry_seconds: float) -> None:
        now = time.monotonic()
        if self.process is not None:
            status = self.process.poll()
            if status is None:
                if self.terminate_at is not None:
                    if now >= self.terminate_at:
                        try:
                            self.process.kill()
                        except ProcessLookupError:
                            pass
                    return
                try:
                    size = (self.session / "segments.csv").stat().st_size if self.session else 0
                except OSError:
                    size = 0
                if size > self.manifest_size:
                    self.manifest_size = size
                    self.last_progress = now
                    self.state = "recording"
                elif now - self.last_progress >= max(30, 2 * segment_seconds + 15):
                    LOG.warning("%s has no finalized segments; restarting capture", self.court)
                    self.state = "stalled"
                    self.terminate_at = now + 5
                    try:
                        self.process.send_signal(signal.SIGINT)
                    except ProcessLookupError:
                        pass
                return
            LOG.warning("%s stopped (exit=%s); retrying in %.1fs", self.court, status, retry_seconds)
            self.process = None
            self.state = "reconnecting"
            self.retry_at = now + retry_seconds
        if now < self.retry_at:
            return
        try:
            session = new_session(root, self.court)
            self.process = subprocess.Popen(
                ffmpeg_command(self.url, session, segment_seconds),
                start_new_session=True,
            )
            self.session = session
            self.last_progress = now
            self.manifest_size = 0
            self.terminate_at = None
            self.state = "connecting" if self.state != "reconnecting" else "reconnecting"
            LOG.info("%s recording session: %s", self.court, session)
        except OSError as exc:
            LOG.error("%s could not start: %s", self.court, exc)
            self.state = "reconnecting"
            self.retry_at = now + retry_seconds


def shutdown(cameras: list[Camera]) -> None:
    active = [c.process for c in cameras if c.process is not None]
    for proc in active:
        if proc.poll() is None:
            try:
                proc.send_signal(signal.SIGINT)
            except ProcessLookupError:
                pass
    deadline = time.monotonic() + 8
    for proc in active:
        try:
            proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()



@dataclass(frozen=True)
class RecordingWindow:
    """Daily half-open local-time window, including windows crossing midnight."""

    start: wall_time = wall_time(18, 0)
    end: wall_time = wall_time(0, 0)

    def __post_init__(self) -> None:
        if self.start == self.end:
            raise ValueError("Start and end must differ; use manual mode for continuous recording")
        if self.start.tzinfo is not None or self.end.tzinfo is not None:
            raise ValueError("Schedule must use local wall-clock times")

    def includes(self, now: datetime) -> bool:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("An aware datetime is required")
        local = now.astimezone(ARENA_ZONE).time()
        if self.start < self.end:
            return self.start <= local < self.end
        return local >= self.start or local < self.end


def parse_wall_time(value: str) -> wall_time:
    try:
        parsed = datetime.strptime(value, "%H:%M").time()
        if parsed.strftime("%H:%M") != value:
            raise ValueError
        return parsed
    except ValueError:
        raise argparse.ArgumentTypeError("Use HH:MM (00:00 to 23:59)") from None


@dataclass
class RecordingSupervisor:
    cameras: list[Camera]
    root: Path
    segment_seconds: int
    retry_seconds: float
    window: RecordingWindow | None = None
    active: bool | None = None

    def tick(self, now: datetime) -> None:
        allowed = self.window is None or self.window.includes(now)
        if allowed != self.active:
            LOG.info("Recording window %s", "open" if allowed else "closed")
            if not allowed:
                shutdown(self.cameras)
                for camera in self.cameras:
                    camera.process = None
                    camera.retry_at = 0.0
                    camera.state = "outside_window"
            self.active = allowed
        if allowed:
            for camera in self.cameras:
                if camera.state == "outside_window":
                    camera.state = "connecting"
                camera.tick(self.root, self.segment_seconds, self.retry_seconds)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("storage/recordings"))
    parser.add_argument("--segment-seconds", type=int, default=60)
    parser.add_argument("--retry-seconds", type=float, default=3)
    parser.add_argument("--rtsp-base", default="rtsp://127.0.0.1:8554")
    parser.add_argument("--scheduled", action="store_true", help="Record only in the daily local-time window")
    parser.add_argument("--start", type=parse_wall_time, default=None)
    parser.add_argument("--end", type=parse_wall_time, default=None)
    parser.add_argument("--check-schedule", action="store_true", help="Print the current schedule state without starting FFmpeg")
    args = parser.parse_args()
    root = args.root.resolve()
    def configured_window():
        settings = load_settings(root.parent)
        return RecordingWindow(args.start or parse_wall_time(settings.start), args.end or parse_wall_time(settings.end))
    try:
        window = configured_window() if args.scheduled or args.check_schedule else RecordingWindow(args.start or wall_time(18), args.end or wall_time(0))
    except ValueError as exc:
        parser.error(str(exc))
    if args.check_schedule:
        now = datetime.now(ARENA_ZONE)
        print(f"Local time: {now.isoformat(timespec='seconds')}; window: {window.start:%H:%M}-{window.end:%H:%M}; {'OPEN' if window.includes(now) else 'CLOSED'}")
        return 0
    if args.segment_seconds < 1 or args.retry_seconds < 1:
        parser.error("segment and retry durations must be at least 1 second")
    if shutil.which("ffmpeg") is None:
        parser.error("FFmpeg must be installed")
    root = args.root.resolve()
    require_recordings_mount(args.root.absolute().parent)
    root.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cameras = [Camera(court, f"{args.rtsp_base.rstrip('/')}/{court}") for court in COURTS]
    supervisor = RecordingSupervisor(cameras, root, args.segment_seconds, args.retry_seconds,
                                     window if args.scheduled else None)
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    # Keep a shared lock for the entire active recording window, including shutdown.
    # Outside the window the recorder stays alive but does not pin storage.
    guard = ExitStack()
    held = False
    next_settings_check = 0.0
    next_heartbeat = 0.0
    next_capacity_check = 0.0
    # Only one recorder can own a storage root/heartbeat.
    instance = (root.parent / '.recorder-instance.lock').open('a')
    try:
        fcntl.flock(instance, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        instance.close()
        LOG.error("Another recorder is already running for this storage")
        return 1

    def heartbeat(now, states, *, running=True):
        try:
            publish(root.parent, states, now, running=running)
        except OSError:
            LOG.exception("Could not write recorder heartbeat")

    try:
        while not stopping:
            now = datetime.now(UTC)
            if args.scheduled and time.monotonic() >= next_settings_check:
                try:
                    supervisor.window = configured_window()
                except (ValueError, OSError):
                    LOG.exception("Invalid settings; retaining last valid recording window")
                next_settings_check = time.monotonic() + 2
            allowed = supervisor.window is None or supervisor.window.includes(now)
            if time.monotonic() >= next_capacity_check:
                try:
                    require_recordings_mount(args.root.absolute().parent)
                    if allowed:
                        require_recording_capacity(root.parent)
                except (StorageUnavailable, OSError, ValueError) as exc:
                    LOG.error("Recording storage unavailable: %s", exc)
                    return 1
                next_capacity_check = time.monotonic() + 2
            if allowed and not held:
                try:
                    guard.enter_context(storage_lock(root.parent))
                    held = True
                except StorageBusy:
                    LOG.warning("Maintenance active; recording will retry in one second")
                    heartbeat(now, dict.fromkeys(COURTS, "storage_busy"))
                    time.sleep(1)
                    continue
            supervisor.tick(now)
            if not allowed and held:
                guard.close()
                held = False
            if time.monotonic() >= next_heartbeat:
                heartbeat(now, {c.court: c.state for c in cameras})
                next_heartbeat = time.monotonic() + 2
            time.sleep(0.25)
    finally:
        try:
            shutdown(cameras)
        finally:
            guard.close()
            heartbeat(datetime.now(UTC), dict.fromkeys(COURTS, "offline"), running=False)
            instance.close()
        LOG.info("Recorder stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
