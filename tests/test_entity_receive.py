import asyncio
import tempfile
import threading
import unittest

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect, dispatcher_send

from custom_components.eltako.binary_sensor import EltakoBinarySensor
from custom_components.eltako.const import ELTAKO_GLOBAL_EVENT_BUS_ID
from eltakobus import AddressExpression
from eltakobus.eep import EEP
from eltakobus.message import RPSMessage

from tests.mocks import GatewayMock

ADDRESS = b'\xfe\xdb\xb6\x40'


class TestReceivedTelegrams(unittest.IsolatedAsyncioTestCase):

    async def test_telegrams_are_handled_on_the_event_loop_in_arrival_order(self) -> None:
        gateway = GatewayMock(dev_id=123)
        entity = EltakoBinarySensor(Platform.BINARY_SENSOR, gateway, AddressExpression((ADDRESS, None)),
                                    "device name", EEP.find("F6-02-01"), "none", False, None)
        handled = []
        entity.value_changed = lambda msg: handled.append((msg, threading.get_ident()))
        pressed = RPSMessage(ADDRESS, status=0x30, data=b'\x70')
        released = RPSMessage(ADDRESS, status=0x20, data=b'\x00')

        with tempfile.TemporaryDirectory() as config_dir:
            hass = HomeAssistant(config_dir)
            async_dispatcher_connect(hass, ELTAKO_GLOBAL_EVENT_BUS_ID, entity._message_received_callback)

            # The gateway sends from the thread that reads the serial port.
            def receive_from_serial_bus() -> None:
                for msg in (pressed, released):
                    dispatcher_send(hass, ELTAKO_GLOBAL_EVENT_BUS_ID, {'gateway': gateway, 'esp2_msg': msg})

            await asyncio.to_thread(receive_from_serial_bus)
            await hass.async_block_till_done()
            await hass.async_stop(force=True)

        loop_thread = threading.get_ident()
        self.assertEqual(handled, [(pressed, loop_thread), (released, loop_thread)])
