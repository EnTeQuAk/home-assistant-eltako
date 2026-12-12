import tempfile
import unittest
from unittest import mock

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from custom_components.eltako.binary_sensor import EltakoBinarySensor
from custom_components.eltako.const import ELTAKO_GLOBAL_EVENT_BUS_ID
from eltakobus import AddressExpression
from eltakobus.eep import EEP
from eltakobus.message import ESP2Message, EltakoWrapped1BS, RPSMessage, VLDMessage

from tests.mocks import GatewayMock

# GatewayMock's base id is FF-AA-80-00, so the bus device at local address
# 00-00-00-01 has the external address FF-AA-80-01.
BUS_LOCAL = b'\x00\x00\x00\x01'
BUS_EXTERNAL = b'\xff\xaa\x80\x01'
WIRELESS = b'\xfe\xdb\xb6\x40'


def rps(address: bytes) -> RPSMessage:
    return RPSMessage(address, status=0x30, data=b'\x70')


class DispatchTestCase(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self) -> None:
        config_dir = tempfile.TemporaryDirectory()
        self.addCleanup(config_dir.cleanup)
        self.hass = HomeAssistant(config_dir.name)
        self.gateway = self.create_gateway(dev_id=123)

    async def asyncTearDown(self) -> None:
        await self.hass.async_stop(force=True)

    def create_gateway(self, dev_id: int) -> GatewayMock:
        gateway = GatewayMock(dev_id=dev_id)
        gateway.hass = self.hass
        gateway._record_telegram = mock.Mock()
        return gateway

    async def add_entity(self, dev_id: str, *additional_addresses: bytes,
                         is_actuator_entity: bool = True) -> EltakoBinarySensor:
        entity = EltakoBinarySensor(Platform.BINARY_SENSOR, self.gateway, AddressExpression.parse(dev_id),
                                    "device name", EEP.find("F6-02-01"), "none", invert_signal=False)
        entity.listen_to_addresses.extend(additional_addresses)
        entity._attr_is_actuator_entity = is_actuator_entity
        entity.hass = self.hass
        entity.value_changed = mock.Mock()
        with mock.patch.object(type(entity), 'async_get_last_state',
                               new=mock.AsyncMock(return_value=None), create=True):
            await entity.async_added_to_hass()
        return entity

    async def receive(self, telegram: ESP2Message, gateway: GatewayMock | None = None) -> None:
        (gateway or self.gateway)._handle_received_message(telegram)
        await self.hass.async_block_till_done()


class TestReceivedTelegrams(DispatchTestCase):

    async def test_telegram_reaches_its_entity_once_in_external_form(self) -> None:
        cases = [
            ("local bus address", "00-00-00-01", rps(BUS_LOCAL), BUS_EXTERNAL),
            ("external bus address", "FF-AA-80-01", rps(BUS_LOCAL), BUS_EXTERNAL),
            # A gateway which hears the radio relay of the bus receives the external form.
            ("relayed bus telegram", "00-00-00-01", rps(BUS_EXTERNAL), BUS_EXTERNAL),
            # The global bus keeps the local address of a bus contact.
            ("bus contact", "00-00-00-01", EltakoWrapped1BS(BUS_LOCAL, 0x00, b'\x09'), BUS_LOCAL),
            ("wireless", "FE-DB-B6-40", rps(WIRELESS), WIRELESS),
            ("native VLD", "FE-DB-B6-40", VLDMessage(WIRELESS, 0x00, b'\x04\x60\x64'), WIRELESS),
        ]
        for name, dev_id, telegram, address in cases:
            with self.subTest(name):
                entity = await self.add_entity(dev_id)
                await self.receive(telegram)
                entity.value_changed.assert_called_once()
                self.assertEqual(entity.value_changed.call_args.args[0].address, address)
                entity._unsubscribe_from_telegrams()

    async def test_sent_telegram_reaches_its_entity(self) -> None:
        # For example a button telegram sent through the send_message service.
        entity = await self.add_entity("FE-DB-B6-40")
        self.gateway.send_message(rps(WIRELESS))
        await self.hass.async_block_till_done()
        entity.value_changed.assert_called_once()

    async def test_sent_telegram_too_large_for_the_base_id_is_still_published(self) -> None:
        # 00-00-B0-01 is the default sender on a bus. Added to a base id near the top of
        # the range, it no longer fits into four bytes.
        received = []

        @callback
        def receive_global(data: dict) -> None:
            received.append(data['esp2_msg'])

        async_dispatcher_connect(self.hass, ELTAKO_GLOBAL_EVENT_BUS_ID, receive_global)
        self.gateway._attr_base_id = AddressExpression.parse("FF-FF-FF-80")
        sender = rps(b'\x00\x00\xb0\x01')
        self.gateway.send_message(sender)
        await self.hass.async_block_till_done()
        self.assertEqual(received, [sender])

    async def test_telegram_of_another_device_does_not_reach_the_entity(self) -> None:
        entity = await self.add_entity("00-00-00-02")
        await self.receive(rps(BUS_LOCAL))
        await self.receive(rps(WIRELESS))
        entity.value_changed.assert_not_called()

    async def test_additional_local_address_is_received(self) -> None:
        # The climate controller adds its room thermostat to listen_to_addresses.
        entity = await self.add_entity("FE-DB-B6-40", b'\x00\x00\x00\x07')
        await self.receive(rps(b'\x00\x00\x00\x07'))
        entity.value_changed.assert_called_once()

    async def test_global_bus_keeps_every_telegram(self) -> None:
        received = []

        @callback
        def receive_global(data: dict) -> None:
            received.append(data['esp2_msg'].body)

        async_dispatcher_connect(self.hass, ELTAKO_GLOBAL_EVENT_BUS_ID, receive_global)
        base_id_answer = ESP2Message(b'\x8b\x98\xff\xaa\x80\x00\x00\x00\x00\x00\x00')
        for telegram in (rps(BUS_LOCAL), rps(WIRELESS), base_id_answer):
            await self.receive(telegram)
        self.assertEqual(received, [rps(BUS_EXTERNAL).body, rps(WIRELESS).body, base_id_answer.body])

    async def test_telegram_received_by_another_gateway_reaches_the_entity(self) -> None:
        # Gateways with the same base id, like a FAM14 and a bus bridge set up with
        # its base id, publish a device on the same signal.
        other_gateway = self.create_gateway(dev_id=456)
        for name, dev_id, telegram in [("bus", "00-00-00-01", rps(BUS_LOCAL)),
                                       ("wireless", "FE-DB-B6-40", rps(WIRELESS))]:
            with self.subTest(name):
                entity = await self.add_entity(dev_id)
                await self.receive(telegram, other_gateway)
                entity.value_changed.assert_called_once()
                entity._unsubscribe_from_telegrams()

    async def test_gateway_entity_ignores_a_telegram_from_the_base_id(self) -> None:
        # The connection state of a gateway carries the base id as its address.
        entity = await self.add_entity("FF-AA-80-00", is_actuator_entity=False)
        await self.receive(rps(b'\xff\xaa\x80\x00'))
        entity.value_changed.assert_not_called()


class TestReportedBaseId(DispatchTestCase):

    async def test_entity_follows_a_base_id_reported_after_it_subscribed(self) -> None:
        cases = [
            ("bus device", "00-00-00-01", ()),
            ("local thermostat of a wireless device", "FE-DB-B6-40", (BUS_LOCAL,)),
        ]
        for name, dev_id, additional in cases:
            with self.subTest(name):
                self.gateway._attr_base_id = AddressExpression.parse("FF-AA-80-00")
                entity = await self.add_entity(dev_id, *additional)

                self.gateway._attr_base_id = AddressExpression.parse("FF-9E-9B-00")
                await entity._async_base_id_changed(self.gateway.base_id)

                await self.receive(rps(BUS_EXTERNAL))
                entity.value_changed.assert_not_called()
                await self.receive(rps(BUS_LOCAL))
                entity.value_changed.assert_called_once()
                entity._unsubscribe_from_telegrams()

    async def test_removed_entity_does_not_subscribe_again(self) -> None:
        # The gateway runs the handler as a task, so it can run after the entity was removed.
        entity = await self.add_entity("00-00-00-01")
        entity._unsubscribe_from_telegrams()
        await entity._async_base_id_changed(self.gateway.base_id)
        await self.receive(rps(BUS_LOCAL))
        entity.value_changed.assert_not_called()


if __name__ == "__main__":
    unittest.main()
