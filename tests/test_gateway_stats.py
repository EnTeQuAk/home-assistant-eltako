import asyncio
import unittest
from unittest import mock

from tests.mocks import GatewayMock


@mock.patch('custom_components.eltako.core.gateway.STATS_UPDATE_INTERVAL', 0.01)
class TestStatsThrottle(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self) -> None:
        self.gateway = GatewayMock(dev_id=123)
        self.gateway.hass.create_task = mock.Mock()
        self.count_handler = mock.Mock()
        self.time_handler = mock.Mock()
        self.gateway.set_received_message_count_handler(self.count_handler)
        self.gateway.set_last_message_received_handler(self.time_handler)

    async def test_burst_is_reported_once_with_the_last_message(self) -> None:
        for _ in range(5):
            self.gateway.report_message_stats()
        await asyncio.sleep(0.05)

        self.count_handler.assert_called_once_with(5)
        self.assertEqual(self.time_handler.call_args.args[0], self.gateway.last_message_received_at)

    async def test_message_after_an_update_schedules_the_next_one(self) -> None:
        self.gateway.report_message_stats()
        await asyncio.sleep(0.05)
        self.gateway.report_message_stats()
        await asyncio.sleep(0.05)

        self.assertEqual([mock.call(1), mock.call(2)], self.count_handler.call_args_list)

    async def test_unload_cancels_a_pending_update(self) -> None:
        self.gateway.report_message_stats()
        await asyncio.sleep(0)
        self.gateway.unload()
        await asyncio.sleep(0.05)

        self.count_handler.assert_not_called()


if __name__ == "__main__":
    unittest.main()
