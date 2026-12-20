"""Match the dispatch windows in tools/trigger_live.gs, including US DST."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def midpoint_seconds(now):
    for zone, start, end in (("Asia/Seoul", 530, 950), ("America/New_York", 560, 980)):
        local = now.astimezone(ZoneInfo(zone))
        if local.weekday() < 5 and start <= local.hour * 60 + local.minute <= end:
            return 150
    return 450


if __name__ == "__main__":
    now = datetime.now(timezone.utc)
    print(f"target={int(now.timestamp()) + midpoint_seconds(now)}")
