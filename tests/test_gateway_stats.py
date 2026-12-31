import unittest

from custom_components.eltako.sensor import (GatewayLastReceivedMessage,
                                             GatewayReceivedMessagesInActiveSession)
from tests.mocks import GatewayMock


class TestGatewayStatSensors(unittest.TestCase):

    def test_polled_sensors_show_the_stats_of_the_gateway(self) -> None:
        gateway = GatewayMock(dev_id=123)
        count = GatewayReceivedMessagesInActiveSession('sensor', gateway)
        last_message = GatewayLastReceivedMessage('sensor', gateway)
        self.assertTrue(count.should_poll)
        self.assertTrue(last_message.should_poll)
        self.assertEqual(count.native_value, 0)
        self.assertIsNone(last_message.native_value)

        gateway.report_message_stats()
        gateway.report_message_stats()

        self.assertEqual(count.native_value, 2)
        self.assertEqual(last_message.native_value, gateway.last_message_received_at)


if __name__ == "__main__":
    unittest.main()
