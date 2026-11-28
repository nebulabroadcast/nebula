import asyncio
import os
import time
from collections.abc import Sequence

from starlette.responses import PlainTextResponse

import nebula
from nebula.enum import JobState, ObjectStatus, ServiceState
from server import APIRequest
from server.dependencies import CurrentUser

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

Sample = tuple[dict[str, object], float]


def escape(value: object) -> str:
    return str(value).replace("\\", r"\\").replace('"', r"\"").replace("\n", r"\n")


def gauge(name: str, help_text: str, samples: Sequence[Sample]) -> list[str]:
    lines = [f"# HELP {name} {help_text}", f"# TYPE {name} gauge"]
    for labels, value in samples:
        label_str = ",".join(f'{k}="{escape(v)}"' for k, v in labels.items())
        lines.append(f"{name}{{{label_str}}} {value}")
    return lines


async def job_metrics(now: float) -> list[str]:
    actions = {
        row["id"]: row["title"]
        for row in await nebula.db.fetch("SELECT id, title FROM actions")
    }
    counts: dict[tuple[int, int], int] = {}
    oldest: dict[int, float] = {}
    rows = await nebula.db.fetch(
        """
        SELECT id_action, status, count(*) AS count,
            min(creation_time) AS oldest
        FROM jobs GROUP BY id_action, status
        """
    )
    waiting = (JobState.PENDING, JobState.RESTART)
    for row in rows:
        counts[row["id_action"], row["status"]] = row["count"]
        if row["status"] in waiting and row["oldest"]:
            age = now - row["oldest"]
            oldest[row["id_action"]] = max(oldest.get(row["id_action"], 0), age)

    # every state of every action, so a series drops to 0 instead of vanishing
    jobs = [
        (
            {"action": title, "state": state.name.lower()},
            counts.get((id_action, state), 0),
        )
        for id_action, title in actions.items()
        for state in JobState
    ]
    pending_age = [
        ({"action": title}, round(oldest.get(id_action, 0)))
        for id_action, title in actions.items()
    ]
    return gauge("nebula_jobs", "Number of jobs by action and state", jobs) + gauge(
        "nebula_jobs_oldest_pending_seconds",
        "Age of the oldest pending (or restarted) job of the action, 0 if none",
        pending_age,
    )


async def service_metrics(now: float) -> list[str]:
    rows = await nebula.db.fetch(
        "SELECT title, service_type, host, autostart, state, last_seen FROM services"
    )
    up: list[Sample] = []
    seen: list[Sample] = []
    for row in rows:
        labels: dict[str, object] = {
            "service": row["title"],
            "type": row["service_type"],
            "host": row["host"],
            "autostart": str(row["autostart"]).lower(),
        }
        up.append((labels, int(row["state"] == ServiceState.STARTED)))
        seen.append((labels, round(now - row["last_seen"])))
    return gauge("nebula_service_up", "1 if the service state is started", up) + gauge(
        "nebula_service_last_seen_seconds",
        "Seconds since the last heartbeat of the service",
        seen,
    )


def storage_samples() -> list[Sample]:
    # configured storages plus /mnt/<site>_NN without settings (local mounts)
    ids = {s.id for s in nebula.settings.storages}
    prefix = f"{nebula.config.site_name}_"
    for name in os.listdir("/mnt"):
        if name.startswith(prefix) and name.removeprefix(prefix).isdigit():
            ids.add(int(name.removeprefix(prefix)))
    samples: list[Sample] = []
    for id_storage in sorted(ids):
        storage = nebula.storages[id_storage]
        if storage.enabled:
            samples.append(
                ({"storage": id_storage, "name": storage.name}, int(storage.is_mounted))
            )
    return samples


async def storage_metrics() -> list[str]:
    # filesystem access, and a stale network mount can block
    samples = await asyncio.to_thread(storage_samples)
    return gauge("nebula_storage_available", "1 if the storage is mounted", samples)


async def last_start(table: str, id_channel: int) -> int | None:
    # ORDER BY start DESC LIMIT 1 walks the start index backwards (both tables)
    row = await nebula.db.fetchrow(
        f"SELECT start FROM {table} WHERE id_channel = $1"  # noqa: S608
        " ORDER BY start DESC LIMIT 1",
        id_channel,
    )
    return row["start"] if row else None


async def channel_metrics(now: float) -> list[str]:
    asrun: list[Sample] = []
    ahead: list[Sample] = []
    for channel in nebula.settings.playout_channels:
        labels: dict[str, object] = {"channel": channel.id, "name": channel.name}
        if last_aired := await last_start("asrun", channel.id):
            asrun.append((labels, round(now - last_aired)))
        if last_event := await last_start("events", channel.id):
            ahead.append((labels, round(last_event - now)))
    return gauge(
        "nebula_channel_last_asrun_seconds",
        "Seconds since the last item started on air in the channel",
        asrun,
    ) + gauge(
        "nebula_channel_schedule_ahead_seconds",
        "Seconds until the start of the last scheduled event (negative: in the past)",
        ahead,
    )


async def asset_metrics() -> list[str]:
    rows = await nebula.db.fetch("SELECT status, count(*) FROM assets GROUP BY status")
    counts = {row["status"]: row["count"] for row in rows}
    item_only = (ObjectStatus.AIRED, ObjectStatus.ONAIR)
    samples: list[Sample] = [
        ({"status": status.name.lower()}, counts.get(status, 0))
        for status in ObjectStatus
        if status not in item_only
    ]
    return gauge("nebula_assets", "Number of assets by status", samples)


class MetricsRequest(APIRequest):
    """Metrics in the Prometheus text format.

    Any authenticated user can read them. For Prometheus, create a user
    without permissions, give it an API key and send it in the `x-api-key`
    header (`http_headers` in the scrape config).
    """

    name = "metrics"
    title = "Prometheus metrics"
    category = "System"
    methods = ["GET"]

    async def handle(self, user: CurrentUser) -> PlainTextResponse:
        _ = user
        now = time.time()
        lines = [
            *await job_metrics(now),
            *await service_metrics(now),
            *await storage_metrics(),
            *await channel_metrics(now),
            *await asset_metrics(),
        ]
        return PlainTextResponse("\n".join(lines) + "\n", media_type=CONTENT_TYPE)
