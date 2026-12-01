from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable
from typing import Never
from unittest.mock import create_autospec

import grpc
import grpc.aio
import hikari
from google.rpc import error_details_pb2, status_pb2  # pyright: ignore[reportMissingTypeStubs]
from librebots.hub.v1 import guilds_pb2, guilds_pb2_grpc

type Context[Request, Response] = grpc.aio.ServicerContext[Request, Awaitable[Response]]
type WatchFeed = asyncio.Queue[guilds_pb2.GuildSettings | grpc.StatusCode | None]


def on_shard(shard: int, nth: int = 1, count: int = 4) -> int:
    return (count * nth + shard) << 22


class FakeGuilds(guilds_pb2_grpc.GuildServiceServicer):
    def __init__(self) -> None:
        self.log: list[str] = []
        self.joined: list[guilds_pb2.GuildJoinedRequest] = []
        self.synced: list[guilds_pb2.SyncGuildsRequest] = []
        self.attempts: list[str] = []
        self.failing: set[str] = set()
        self.stalled: set[str] = set()
        self.stall_started = asyncio.Event()
        self._never = asyncio.Event()
        self.locales: dict[int, str] = {}
        self.lookups = 0
        self.hold_next_lookup: asyncio.Event | None = None
        self.lookup_held = asyncio.Event()
        self.watches: asyncio.Queue[WatchFeed] = asyncio.Queue()
        self.watched: list[guilds_pb2.WatchGuildSettingsRequest] = []
        self.send_watch_headers = asyncio.Event()
        self.send_watch_headers.set()
        self.watch_ended = asyncio.Event()

    async def _check[Request, Response](self, name: str, context: Context[Request, Response]) -> None:
        self.attempts.append(name)
        if name in self.failing:
            await context.abort(grpc.StatusCode.UNAVAILABLE, "hub is down")
        if name in self.stalled:
            self.stall_started.set()
            await self._never.wait()

    async def GuildJoined(
        self,
        request: guilds_pb2.GuildJoinedRequest,
        context: Context[guilds_pb2.GuildJoinedRequest, guilds_pb2.GuildJoinedResponse],
    ) -> guilds_pb2.GuildJoinedResponse:
        await self._check("joined", context)
        self.log.append(f"joined {request.guild_id}")
        self.joined.append(request)
        settings = guilds_pb2.GuildSettings(
            guild_id=request.guild_id, locale=self.locales.setdefault(request.guild_id, "de")
        )
        return guilds_pb2.GuildJoinedResponse(settings=settings)

    async def GuildLeft(
        self,
        request: guilds_pb2.GuildLeftRequest,
        context: Context[guilds_pb2.GuildLeftRequest, guilds_pb2.GuildLeftResponse],
    ) -> guilds_pb2.GuildLeftResponse:
        await self._check("left", context)
        self.log.append(f"left {request.guild_id}")
        return guilds_pb2.GuildLeftResponse()

    async def SyncGuilds(
        self,
        request: guilds_pb2.SyncGuildsRequest,
        context: Context[guilds_pb2.SyncGuildsRequest, guilds_pb2.SyncGuildsResponse],
    ) -> guilds_pb2.SyncGuildsResponse:
        await self._check("sync", context)
        self.log.append(f"sync {','.join(str(guild.guild_id) for guild in request.guilds)}")
        self.synced.append(request)
        return guilds_pb2.SyncGuildsResponse(joined=1, left=2)

    async def GetGuildSettings(
        self,
        request: guilds_pb2.GetGuildSettingsRequest,
        context: Context[guilds_pb2.GetGuildSettingsRequest, guilds_pb2.GetGuildSettingsResponse],
    ) -> guilds_pb2.GetGuildSettingsResponse:
        self.lookups += 1
        if (release := self.hold_next_lookup) is not None:
            self.hold_next_lookup = None
            self.lookup_held.set()
            await release.wait()
        if request.guild_id not in self.locales:
            await self._abort_not_registered(context)
        settings = guilds_pb2.GuildSettings(guild_id=request.guild_id, locale=self.locales[request.guild_id])
        return guilds_pb2.GetGuildSettingsResponse(settings=settings)

    async def UpdateGuildSettings(
        self,
        request: guilds_pb2.UpdateGuildSettingsRequest,
        context: Context[guilds_pb2.UpdateGuildSettingsRequest, guilds_pb2.UpdateGuildSettingsResponse],
    ) -> guilds_pb2.UpdateGuildSettingsResponse:
        if request.guild_id not in self.locales:
            await self._abort_not_registered(context)
        self.locales[request.guild_id] = request.locale
        settings = guilds_pb2.GuildSettings(guild_id=request.guild_id, locale=request.locale)
        return guilds_pb2.UpdateGuildSettingsResponse(settings=settings)

    async def WatchGuildSettings(
        self,
        request: guilds_pb2.WatchGuildSettingsRequest,
        context: grpc.aio.ServicerContext[
            guilds_pb2.WatchGuildSettingsRequest, AsyncIterator[guilds_pb2.WatchGuildSettingsResponse]
        ],
    ) -> AsyncIterator[guilds_pb2.WatchGuildSettingsResponse]:
        feed: WatchFeed = asyncio.Queue()
        self.watched.append(request)
        await self.watches.put(feed)
        try:
            await self.send_watch_headers.wait()
            await context.send_initial_metadata(())
            while (item := await feed.get()) is not None:
                if isinstance(item, grpc.StatusCode):
                    await context.abort(item, "watch broke")
                yield guilds_pb2.WatchGuildSettingsResponse(settings=item)
        finally:
            self.watch_ended.set()

    async def _abort_not_registered[Request, Response](self, context: Context[Request, Response]) -> Never:
        status = status_pb2.Status(code=grpc.StatusCode.NOT_FOUND.value[0], message="guild is not registered")
        status.details.add().Pack(
            error_details_pb2.ErrorInfo(reason="REASON_GUILD_NOT_REGISTERED", domain="hub.libre-bots")
        )
        details = (("grpc-status-details-bin", status.SerializeToString()),)
        await context.abort(grpc.StatusCode.NOT_FOUND, "guild is not registered", trailing_metadata=details)


def own_guild(guild_id: int, members: int = 1) -> hikari.OwnGuild:
    guild = create_autospec(hikari.OwnGuild, instance=True)
    guild.id = hikari.Snowflake(guild_id)
    guild.approximate_member_count = members
    return guild


class Listing:
    def __init__(self, guilds: list[hikari.OwnGuild]) -> None:
        self.guilds = guilds
        self.started = asyncio.Event()
        self.proceed = asyncio.Event()
        self.proceed.set()
        rest = create_autospec(hikari.api.RESTClient, instance=True)
        rest.fetch_my_guilds.side_effect = self._guilds
        self.rest: hikari.api.RESTClient = rest

    async def _guilds(self) -> AsyncIterator[hikari.OwnGuild]:
        self.started.set()
        await self.proceed.wait()
        for guild in self.guilds:
            yield guild
