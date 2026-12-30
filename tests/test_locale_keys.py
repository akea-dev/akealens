"""Catch missing and orphaned locale keys, including dynamically built settings/help keys.

Server errors and camera status keys can be forwarded as strings at the HTTP
boundary. The conservative reference check also counts exact source literals
for those cases, rather than assuming every key appears in a t() call.
"""
import ast
import re
import unittest
import jinja2
from jinja2 import nodes
from test_i18n import base, i18n
from akealens.runtime_settings import FIELDS
from akealens.home_assistant import SCOPES
from akealens.ptz_control import MODES
from akealens.camera_controls import BABY_LEVELS, CONTROLS, VOLUME


class LocaleKeys(unittest.TestCase):
    def test_key_references(self):
        reference = set(i18n.CATALOGS['en'])
        direct = set()
        generated = {'setting_'+f.key for f in FIELDS} | {'hint_'+f.key for f in FIELDS}
        generated |= {'help_'+f.key for f in FIELDS}
        generated |= {scope if scope.startswith('ptz_') else 'ha_' + scope for scope in SCOPES}
        # The shared checkbox macro also renders the SQLite-backed Integrity preference.
        generated |= {'setting_integrity_enabled', 'help_integrity_enabled'}
        generated |= {f.category for f in FIELDS}
        generated |= {'ptz_'+mode for mode in MODES}
        generated |= {'cam_'+name for name in CONTROLS}
        generated |= {'cam_'+value for spec in CONTROLS.values() if spec.options != VOLUME for value in spec.options}
        generated |= {'cam_'+value for value in BABY_LEVELS}
        # Capacity diagnostics are keyed by worker results and metric names.
        suffixes = {
            # Device actions, alert choices, schedules and restart responses
            # are translated by their validated wire values.
            'tapo_': {'horizontal', 'vertical', 'stop', 'sound', 'light', 'both',
                      'reboot', 'upgrade', 'accepted', 'rejected', 'uncertain'},
            'tapo_fw_': {'normal', 'downloading', 'upgrading', 'failed'},
            'capacity_': {'running','completed','capacity_reached','cancelled','failed'},
            'capacity_reason_': {
                'cpu','container_limits','storage_io','storage_space','memory','temperature','web','recording',
                'production','metrics_unavailable','test_budget','user_workload','fixture_unavailable','audio_profile',
                'worker_error','timeout','interrupted','configuration_changed','cleanup','recovery','cpu_throttle','archive_delay','archive_backlog',
            },
            'capacity_advice_': {'cpu','container_limits','storage_io','memory','temperature','recording','cpu_throttle'},
            'capacity_assess_': {'available','at','above','unavailable'},
            'capacity_phase_': {'baseline','warming','recording','validating'},
            'capacity_step_': {'first','increase','refine'},
            'capacity_buffer_mode_': {'ram','disk','waiting'},
            'capacity_buffer_reason_': {'disabled','allocation_failed','recovering','memory_pressure','memory_unknown'},
            'timeline_provisional_': {'recording','processing','delayed'},
            'capacity_path_': {'recorder','archive'},
            'health_': {'app','database','gateway','listener','supervisor','indexer','storage','buffer',
                        'camera','frame','segment','subscription','notification','archive','integrity',
                        'temperature','io_pressure','memory_pressure'},
            'health_state_': {'healthy','degraded','failed','initializing','unverified','disabled',
                              'not_applicable','startup','shutdown','reconfigure'},
            'health_scope_': {'linux','cgroup','sensor'},
            'integrity_': {'covered','partial','missing','pending','unknown','ignored','reset','expired',
                           'clock','policy','unsupported','inactive','alternate_source','classification','storage','index','unavailable',
                           'video_gap','no_video','no_person','segments_unavailable','join_timing','waiting','verified_result','initial','transition','confirmation',
                           'source_conflict','input','qualifying','verification','observed','interrupted','disabled'},
        }
        generated |= {prefix + key for prefix, keys in suffixes.items() for key in keys}
        env = jinja2.Environment()
        for file in (base/'templates').rglob('*.html'):
            tree = env.parse(file.read_text(encoding='utf-8'))
            for call in tree.find_all(nodes.Call):
                if not isinstance(call.node, nodes.Name) or not call.args:
                    continue
                arg = call.args[0]
                if call.node.name == 't':
                    if isinstance(arg, nodes.Const) and isinstance(arg.value, str):
                        direct.add(arg.value)
                    elif isinstance(arg, nodes.CondExpr):
                        direct.update(branch.value for branch in (arg.expr1, arg.expr2) if isinstance(branch,nodes.Const) and isinstance(branch.value,str))
                elif call.node.name == 'info' and len(call.args) < 3 and not any(k.key == 'help_text' for k in call.kwargs):
                    branches = (arg.expr1, arg.expr2) if isinstance(arg, nodes.CondExpr) else (arg,)
                    generated.update('help_' + k.value for k in branches if isinstance(k, nodes.Const))
        # Both account types use shared label and help macros.
        for kind in ('local', 'tapo'):
            generated.update({'credential_' + kind, 'help_credential_' + kind})
        # Profile password help is generated from a tuple of field names.
        generated |= {'help_'+name for name in ('current_password','new_password','repeat_password')}
        files = [p for p in base.parent.rglob('*') if p.is_file() and p.suffix in ('.py','.html','.js') and 'vendor' not in p.parts]
        corpus = '\n'.join(p.read_text(encoding='utf-8') for p in files)
        for file in files:
            if file.suffix == '.py':
                for call in ast.walk(ast.parse(file.read_text(encoding='utf-8'))):
                    if isinstance(call,ast.Call) and isinstance(call.func,ast.Name) and call.func.id in ('t','flash') and call.args and isinstance(call.args[0],ast.Constant) and isinstance(call.args[0].value,str):
                        direct.add(call.args[0].value)
            elif file.suffix == '.js':
                direct.update(m.group(2) for m in re.finditer(r'''akealensT\(\s*(['"])(.*?)\1''',file.read_text(encoding='utf-8')))
        self.assertFalse((direct|generated)-reference, 'Missing keys: '+str((direct|generated)-reference))
        # Other references are data-driven (role/status, error text, menu labels).
        # For these require an exact quoted source literal, not a substring match.
        orphans = {k for k in reference-generated-direct if not any(q+k+q in corpus for q in ('"',"'"))}
        self.assertFalse(orphans, 'Orphaned keys: '+str(orphans))
        self.assertNotIn('const messages = {', (base/'static/i18n.js').read_text())
        self.assertFalse((base/'translations.json').exists())


if __name__ == '__main__':
    unittest.main()
