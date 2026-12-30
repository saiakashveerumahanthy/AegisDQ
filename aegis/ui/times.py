from datetime import datetime
from zoneinfo import ZoneInfo


def short_time(value: str, zone: str | None) -> str:
    """Show a time in the viewer's own time zone. The server's clock may be set to another one."""
    return datetime.fromisoformat(value).astimezone(ZoneInfo(zone) if zone else None).strftime("%d %b, %H:%M:%S")
