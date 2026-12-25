"""The operator must be able to tell design, current evidence and history apart."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.config import defaults
from app.main import create_app
from app.state import TelemetryService


class DashboardApiTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.now = 1_780_000_000
        config = defaults()
        config['profile'] = 'simulated_demo'
        config['alerts']['enabled'] = True
        self.store = TelemetryService(Path(scratch.name)/'data.db', clock=lambda:self.now,
                                      monotonic=lambda:self.now, config=config)
        self.addCleanup(self.store.close)
        self.store.set_mqtt_subscription_active(True)
        with patch.dict(os.environ, {'WAREHOUSE_SCENE':'local-demo', 'WAREHOUSE_INSTANCE':'f'*32,
                                     'DEMO_MODE':'true', 'SIM_MQTT_PORT':'21886'}, clear=True):
            self.client = create_app(self.store).test_client()

    def sample(self, seq):
        self.store.ingest(json.dumps(dict(device_id='cabinet-01', boot_id='a'*32,
                                          seq=seq, temperature_c=32, humidity_pct=55)))
        self.now += 5

    def test_plan_never_masquerades_as_an_observation_or_accepts_writes(self):
        plan = self.client.get('/api/topology')
        self.assertEqual(plan.status_code, 200)
        self.assertEqual(plan.json['scope'], 'vmware_baseline')
        self.assertIs(plan.json['observed'], False)
        self.assertNotIn('instance_id', plan.json)
        self.assertEqual(self.client.post('/api/topology').status_code, 405)
        health = self.client.get('/api/health').json
        self.assertEqual(set(health['components']), {'broker', 'telemetry', 'storage'})
        self.assertEqual(health['components']['storage']['state'], 'unknown')
        self.assertEqual(health['state'], 'unknown')
        html = self.client.get('/').get_data(as_text=True)
        self.assertIn('data-now="1780000000000"', html)
        self.assertNotIn('data-component="wan"', html)
        self.assertIn('容器内 1883 · 本机 21886', html)
        self.assertNotIn('11883', html)
        self.assertEqual(html.count('data-zone="'), 4)
        for name in ['dashboard.css', 'dashboard.js', 'history.js']:
            with self.client.get('/static/'+name) as resource:
                self.assertEqual(resource.status_code, 200)
                self.assertIn('/static/'+name, html)

    def test_active_threshold_outlives_50_newer_incidents(self):
        with self.assertLogs('warehouse', level='WARNING'):
            for seq in range(1, 8):
                self.sample(seq)
            for _ in range(56):
                self.store.set_mqtt_subscription_active(False)
                self.store.tick()
                self.store.set_mqtt_subscription_active(True)
                self.store.tick()
        history = self.client.get('/api/events?limit=50').json['events']
        self.assertEqual(len(history), 50)
        self.assertTrue(all(item['ended_at'] for item in history))
        active = self.client.get('/api/health').json['active_events']
        self.assertEqual([item['rule_id'] for item in active], ['temperature_c_high'])
        self.assertEqual(active[0]['recovery_observation'], 'unknown')

    def test_raw_history_reports_truncation_and_session_identity(self):
        for seq in range(1, 4):
            self.sample(seq)
        short = self.client.get('/api/history?limit=2').json
        self.assertTrue(short['truncated'])
        self.assertEqual([row['seq'] for row in short['readings']], [2, 3])
        self.assertEqual(short['readings'][0]['boot_id'], 'a'*32)
        self.assertFalse(self.client.get('/api/history?limit=3').json['truncated'])
