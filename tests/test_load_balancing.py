"""Offline regression tests for net-grid-only control (no HA/device access)."""
import ast
import json
import sys
import types
import unittest
from datetime import datetime, UTC, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

root = Path(__file__).resolve().parents[1] / "custom_components" / "hager_local"
pkg = types.ModuleType("hager_grid_test")
pkg.__path__ = [str(root)]
sys.modules[pkg.__name__] = pkg
from hager_grid_test.load_balancing import (
    GridPower, budget_current, reading_is_fresh, power_reading,
)
from hager_grid_test.current_control import current_bounds

now = datetime.now(UTC)
def target(imported, car, current=32, apparent=True, contract="6", export=0, reserve=500):
    return min(32,budget_current(contract,GridPower(imported,export,apparent,now),
                                 car,current_a=current,reserve_va=reserve))

class GridTests(unittest.TestCase):
    def test_32a_supported_by_household(self):
        # The grid meter already includes PV/battery output, whatever its source.
        self.assertEqual(target(500,7360),32)
        self.assertEqual(target(5300,7360),32)
        self.assertEqual(target(5500,7360),32)
    def test_start_idle_conservative(self):
        self.assertEqual(target(0,0),21)
        self.assertEqual(target(2000,0),13)
    def test_overload_immediate_reduction(self):
        self.assertLess(target(8000,7360),22)
        self.assertLess(target(6000,7360),32)
        self.assertEqual(target(8000,0),0)
    def test_battery_stops_meter_responds(self):
        # 4 kW of support vanishes: the grid rises 4 kW, no SOC dependency.
        self.assertEqual(target(1200,7360),32)
        self.assertLess(target(8000,7360),32)
    def test_house_load_added_removed(self):
        self.assertLess(target(8000,7360),target(1000,7360))
        self.assertGreater(target(1000,4600,20),20)
    def test_active_power_derating(self):
        self.assertEqual(target(5000,0,apparent=False),0)
        self.assertLess(target(5000,7360,apparent=False),32)
    def test_other_contracts(self):
        self.assertGreater(target(3000,0,contract="9"),target(3000,0,contract="6"))
        self.assertEqual(target(0,0,contract="12"),32)
    def test_configurable_margin(self):
        self.assertLess(target(0,0,reserve=1000),target(0,0,reserve=300))
    def test_stale_and_units(self):
        self.assertFalse(reading_is_fresh(now-timedelta(seconds=16),now,15))
        self.assertFalse(reading_is_fresh(None,now,15))
        self.assertIsNone(power_reading(20,"kWh"))
        self.assertEqual(power_reading(5.5,"kVA"),(5500,True))
    def test_installer_bounds(self):
        for limit in (16,20,32):
            config={"wallboxType":6,"upperCurrentLimit":limit,"lowerCurrentLimit":6,"minChargeCurrent":6}
            self.assertEqual(current_bounds(config).maximum,limit)
    def test_no_battery_dependencies(self):
        src=(root/"load_balancer.py").read_text(encoding="utf-8")
        for forbidden in ("_battery_power(", "ZendureTotalsBridge", "ZendureOfficialBridge", "BATTERY_SOC", "BATTERY_SOURCE"):
            self.assertNotIn(forbidden,src)
        for name in ("config_flow.py","sensor.py","load_balancer.py"):
            ast.parse((root/name).read_text(encoding="utf-8"))
        self.assertNotIn("async_step_batteries",(root/"config_flow.py").read_text(encoding="utf-8"))
    def test_translations(self):
        for name in ("strings.json","translations/en.json","translations/fr.json"):
            d=json.loads((root/name).read_text(encoding="utf-8"))
            self.assertNotIn("batteries",d["options"]["step"]["init"]["menu_options"])
            self.assertIn("grid_reserve_va",d["options"]["step"]["load_balancing"]["data"])
    def test_manual_meter_and_fresh_flow_fallback(self):
        tree=ast.parse((root/"load_balancer.py").read_text(encoding="utf-8"))
        cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="HagerLoadBalancer")
        method=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=="_grid_power")
        env={"datetime":datetime,"GridPower":GridPower,"HagerWallboxSnapshot":object,
             "GRID_NET":"grid_net","GRID_IMPORT":"grid_import","GRID_EXPORT":"grid_export",
             "GRID_EXPORT_POSITIVE":"grid_export_positive","FLOW_EXPORT_POSITIVE":"flow_export_positive",
             "flow_grid_reading":lambda emc,when:emc.reading}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[method],type_ignores=[])),"<grid-source>","exec"),env)
        box=SimpleNamespace(emc_hardware_id="test")
        emc=SimpleNamespace(reading=(1250,now))
        fake=SimpleNamespace(options={"grid_net":"sensor.test_meter"},coordinator=SimpleNamespace(
            data=SimpleNamespace(emcs={"test":emc})))
        fake._meter_power=lambda entity,when:(1700,True,now)
        method=env["_grid_power"]
        self.assertEqual(method(fake,box,now).net_import_va,1700)
        fake.options["grid_export_positive"]=True
        self.assertEqual(method(fake,box,now).net_import_va,1700)
        fake._meter_power=lambda entity,when:None
        self.assertAlmostEqual(method(fake,box,now).net_import_va,1250/0.9)
        emc.reading=None
        self.assertIsNone(method(fake,box,now))

    def test_real_controller_methods(self):
        # Exercise the actual control methods with test doubles, not HA services.
        tree=ast.parse((root/"load_balancer.py").read_text(encoding="utf-8"))
        cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="HagerLoadBalancer")
        methods=[n for n in cls.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in ("_async_manage","_fresh_after_command")]
        node=ast.Module(body=methods,type_ignores=[])
        env={"datetime":datetime,"timedelta":timedelta,"GridPower":GridPower,"HagerWallboxSnapshot":object,
             "STATE_ON":"on","STATE_OFF":"off","CHARGE_SWITCH":"charge_switch","STABLE_HEADROOM_SECONDS":15,
             "INCREASE_STEP_A":2,"current_update_pending":lambda config:config.get("pending",False)}
        exec(compile(ast.fix_missing_locations(node),"<controller-methods>","exec"),env)
        async def run():
            fake=SimpleNamespace(options={},_switch_readback=None,_paused=False,_headroom_since=None,
                    _stop_timer=True,hass=SimpleNamespace(states={}),_last_command_at=None)
            fake.coordinator=SimpleNamespace(entry=SimpleNamespace(options=fake.options))
            fake._async_set_current=AsyncMock(return_value="active")
            box=SimpleNamespace(properties={})
            manage=env["_async_manage"]
            self.assertEqual(await manage(fake,now,box,32,6,12,True,True),"active")
            fake._async_set_current.assert_awaited_once_with(box,12)
            fake._async_set_current.reset_mock()
            await manage(fake,now,box,12,6,32,True,True)
            fake._async_set_current.assert_not_awaited()
            await manage(fake,now+timedelta(seconds=16),box,12,6,32,True,True)
            fake._async_set_current.assert_awaited_once_with(box,14)
            fake._async_set_current.reset_mock()
            await manage(fake,now,box,32,6,None,False,True)
            fake._async_set_current.assert_awaited_once_with(box,6)
            fake._last_command_at=now
            fresh=env["_fresh_after_command"]
            self.assertFalse(fresh(fake,GridPower(100,0,True,now),SimpleNamespace(configuration_received_at=now)))
            self.assertTrue(fresh(fake,GridPower(100,0,True,now+timedelta(seconds=1)),SimpleNamespace(configuration_received_at=now+timedelta(seconds=1))))
        import asyncio
        asyncio.run(run())
if __name__=="__main__":
    unittest.main(verbosity=2)
