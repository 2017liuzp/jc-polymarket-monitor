"""Automatic pre-match window. The heartbeat and manual commands run independently."""
from datetime import datetime, timedelta, timezone

BJ = timezone(timedelta(hours=8))


def is_open(at):
    return 11 <= at.astimezone(BJ).hour < 23


def next_check(at, due):
    local = at.astimezone(BJ)
    end = local.replace(hour=23, minute=0, second=0, microsecond=0)
    if due >= end.timestamp():
        return (end + timedelta(hours=12)).timestamp()
    return due
