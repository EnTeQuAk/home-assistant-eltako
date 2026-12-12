import asyncio
import unittest
from collections.abc import Callable
from typing import Any
from unittest import mock

from homeassistant.const import Platform
from homeassistant.helpers.entity import Entity

from custom_components.eltako.binary_sensor import EltakoBinarySensor
from custom_components.eltako.core import entity as entity_module
from custom_components.eltako.core import gateway as gateway_module
from eltakobus import AddressExpression
from eltakobus.eep import EEP
from eltakobus.message import ESP2Message, EltakoWrapped1BS, RPSMessage, VLDMessage

from tests.mocks import GatewayMock, HassMock

# mock update of Home Assistant
Entity.schedule_update_ha_state = mock.Mock(return_value=None)

# GatewayMock's base id is FF-AA-80-00, so the bus device at local address
# 00-00-00-01 has the external address FF-AA-80-01.
BUS_LOCAL = b'\x00\x00\x00\x01'
BUS_EXTERNAL = b'\xff\xaa\x80\x01'
WIRELESS = b'\xfe\xdb\xb6\x40'


def rps(address: bytes) -> RPSMessage:
    return RPSMessage(address, status=0x30, data=b'\x70')


class Dispatcher:
    """Synchronous stand-in for the Home Assistant dispatcher.

    It connects entities through async_added_to_hass and delivers what the
    gateway sends, so a test sees how often a telegram reaches an entity.
    """

    def __init__(self) -> None:
        self.targets: dict[str, list[Callable[..., Any]]] = {}

    def connect(self, hass: Any, signal: str, target: Callable[..., Any]) -> Callable[[], None]:
        self.targets.setdefault(signal, []).append(target)
        return lambda: self.targets[signal].remove(target)

    def send(self, hass: Any, signal: str, *args: Any) -> None:
        for target in list(self.targets.get(signal, [])):
            target(*args)

    def connected_signals(self) -> list[str]:
        return [signal for signal, targets in self.targets.items() if targets]


class DispatchTestCase(unittest.TestCase):

    def setUp(self):
        self.gateway = GatewayMock(dev_id=123)
        self.dispatcher = Dispatcher()
        for patcher in (
            mock.patch.object(entity_module, 'async_dispatcher_connect', side_effect=self.dispatcher.connect),
            mock.patch.object(gateway_module, 'dispatcher_send', side_effect=self.dispatcher.send),
            mock.patch.object(self.gateway, '_record_telegram'),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def add_entity(self, dev_id: str, *additional_addresses: bytes,
                   is_device: bool = True) -> EltakoBinarySensor:
        entity = EltakoBinarySensor(Platform.BINARY_SENSOR, self.gateway, AddressExpression.parse(dev_id),
                                    "device name", EEP.find("F6-02-01"), "none", False, None)
        entity.listen_to_addresses.extend(additional_addresses)
        entity._attr_is_actuator_entity = is_device
        entity.hass = HassMock()
        entity.value_changed = mock.Mock()
        with mock.patch.object(type(entity), 'async_get_last_state',
                               new=mock.AsyncMock(return_value=None), create=True):
            asyncio.run(entity.async_added_to_hass())
        return entity


class TestReceivedTelegrams(DispatchTestCase):

    def test_telegram_reaches_its_entity_once_in_external_form(self):
        cases = [
            ("local bus address", "00-00-00-01", rps(BUS_LOCAL), BUS_EXTERNAL),
            ("external bus address", "FF-AA-80-01", rps(BUS_LOCAL), BUS_EXTERNAL),
            # A gateway which hears the radio relay of the bus receives the external form.
            ("relayed bus telegram", "00-00-00-01", rps(BUS_EXTERNAL), BUS_EXTERNAL),
            # The global bus keeps the local address of a bus contact.
            ("bus contact", "00-00-00-01", EltakoWrapped1BS(BUS_LOCAL, 0x00, b'\x09'), BUS_LOCAL),
            ("wireless", "FE-DB-B6-40", rps(WIRELESS), WIRELESS),
            ("native VLD", "FE-DB-B6-40", VLDMessage(WIRELESS, 0x00, b'\x04\x60\x64'), WIRELESS),
            # The sent telegram of a button simulated through the send_message service.
            ("sent", "FE-DB-B6-40", rps(WIRELESS), WIRELESS),
        ]
        for name, dev_id, telegram, address in cases:
            with self.subTest(name):
                self.dispatcher.targets.clear()
                entity = self.add_entity(dev_id)
                if name == "sent":
                    self.gateway.send_message(telegram)
                else:
                    self.gateway._handle_received_message(telegram)
                entity.value_changed.assert_called_once()
                self.assertEqual(entity.value_changed.call_args.args[0].address, address)

    def test_telegram_of_another_device_does_not_reach_the_entity(self):
        entity = self.add_entity("00-00-00-02")
        self.gateway._handle_received_message(rps(BUS_LOCAL))
        self.gateway._handle_received_message(rps(WIRELESS))
        entity.value_changed.assert_not_called()

    def test_additional_local_address_is_received(self):
        # The climate controller adds its room thermostat to listen_to_addresses.
        entity = self.add_entity("FE-DB-B6-40", b'\x00\x00\x00\x07')
        self.gateway._handle_received_message(rps(b'\x00\x00\x00\x07'))
        entity.value_changed.assert_called_once()

    def test_global_bus_keeps_every_telegram(self):
        received = []
        self.dispatcher.connect(None, gateway_module.ELTAKO_GLOBAL_EVENT_BUS_ID, received.append)
        base_id_answer = ESP2Message(b'\x8b\x98\xff\xaa\x80\x00\x00\x00\x00\x00\x00')
        for telegram in (rps(BUS_LOCAL), rps(WIRELESS), base_id_answer):
            self.gateway._handle_received_message(telegram)
        self.assertEqual([data['esp2_msg'].body for data in received],
                         [rps(BUS_EXTERNAL).body, rps(WIRELESS).body, base_id_answer.body])

    def test_telegram_received_by_another_gateway_reaches_the_entity(self):
        # A bus bridge inherits the base id of its FAM14, and the radio is one
        # virtual bus, so the signal of a device does not depend on the gateway.
        other_gateway = GatewayMock(dev_id=456)
        other_gateway._record_telegram = mock.Mock()
        for name, dev_id, telegram in [("bus", "00-00-00-01", rps(BUS_LOCAL)),
                                       ("wireless", "FE-DB-B6-40", rps(WIRELESS))]:
            with self.subTest(name):
                self.dispatcher.targets.clear()
                entity = self.add_entity(dev_id)
                other_gateway._handle_received_message(telegram)
                entity.value_changed.assert_called_once()

    def test_gateway_entity_subscribes_to_nothing(self):
        # The connection state of a gateway carries the base id as its address.
        self.add_entity("FF-AA-80-00", is_device=False)
        self.assertEqual(self.dispatcher.connected_signals(), [])


class TestReportedBaseId(DispatchTestCase):

    def test_entity_follows_a_base_id_reported_after_it_subscribed(self):
        cases = [
            ("bus device", "00-00-00-01", ()),
            ("local thermostat of a wireless device", "FE-DB-B6-40", (BUS_LOCAL,)),
        ]
        for name, dev_id, additional in cases:
            with self.subTest(name):
                self.dispatcher.targets.clear()
                self.gateway._attr_base_id = AddressExpression.parse("FF-AA-80-00")
                entity = self.add_entity(dev_id, *additional)

                self.gateway._attr_base_id = AddressExpression.parse("FF-9E-9B-00")
                asyncio.run(entity._async_base_id_changed(self.gateway.base_id))

                self.gateway._handle_received_message(rps(BUS_EXTERNAL))
                entity.value_changed.assert_not_called()
                self.gateway._handle_received_message(rps(BUS_LOCAL))
                entity.value_changed.assert_called_once()

    def test_removed_entity_does_not_subscribe_again(self):
        # The gateway runs the handler as a task, which can run after the removal.
        entity = self.add_entity("00-00-00-01")
        entity._unsubscribe_from_telegrams()
        asyncio.run(entity._async_base_id_changed(self.gateway.base_id))
        self.assertEqual(self.dispatcher.connected_signals(), [])


class TestStatsThrottle(unittest.TestCase):

    def setUp(self):
        self.gateway = GatewayMock(dev_id=123)
        self.count_handler = mock.AsyncMock()
        self.time_handler = mock.AsyncMock()
        self.gateway.set_received_message_count_handler(self.count_handler)
        self.gateway.set_last_message_received_handler(self.time_handler)

    def test_burst_is_reported_once_with_the_last_message(self):
        for _ in range(5):
            self.gateway.report_message_stats()
        self.count_handler.assert_not_called()

        self.gateway._flush_stats()
        self.count_handler.assert_called_once_with(5)
        self.assertEqual(self.time_handler.call_args.args[0], self.gateway.last_message_received_at)

    def test_unload_cancels_a_pending_update(self):
        self.gateway.report_message_stats()
        self.gateway._schedule_stats_flush()
        handle = self.gateway._stats_flush_handle
        self.gateway.unload()
        self.assertTrue(handle.cancelled())


if __name__ == "__main__":
    unittest.main()
