from __future__ import annotations

from collections.abc import Awaitable

import grpc
import grpc.aio
from librebots.hub.v1 import stats_pb2, stats_pb2_grpc


class FakeStats(stats_pb2_grpc.StatsServiceServicer):
    def __init__(self) -> None:
        self.guilds = {"starboard": 1234, "tickets": 7}
        self.failing = False

    async def GetStats(
        self,
        request: stats_pb2.GetStatsRequest,
        context: grpc.aio.ServicerContext[stats_pb2.GetStatsRequest, Awaitable[stats_pb2.GetStatsResponse]],
    ) -> stats_pb2.GetStatsResponse:
        if self.failing:
            await context.abort(grpc.StatusCode.UNAVAILABLE, "hub is down")
        bots = [
            stats_pb2.BotFigures(bot=bot, figures=stats_pb2.Figures(guild_count=count))
            for bot, count in self.guilds.items()
        ]
        return stats_pb2.GetStatsResponse(bots=bots)
