"""Stable machine-readable findings for both check and package."""
from ..lobby.contracts import PROFILE, SDK_VERSION

RULES_VERSION = 'netease-lobby-3.10.1'
SIZE_WARNING = 18000
SIZE_LIMIT = 20480


class Report:
    def __init__(self, stage, strict=False):
        self.stage = stage
        self.strict = strict
        self.findings = []
        self.coverage = {'python_files': 0, 'client_files': 0, 'unclassified_files': 0}

    def add(self, rule, path, message, *, severity='error', platform_code=None, **details):
        if severity == 'warning' and self.strict:
            severity = 'error'
        self.findings.append(dict(rule='MCPY-' + rule, profile=PROFILE, path=str(path),
                                  evidence='compatibility-policy', platform_code=platform_code,
                                  severity=severity, message=message, **details))

    def result(self):
        findings = sorted(self.findings, key=lambda f: (f['path'], f.get('line', 0), f['rule']))
        summary = {level + 's': sum(f['severity'] == level for f in findings)
                   for level in ('error', 'warning', 'info')}
        result = dict(ok=not summary['errors'], target='lobby-map', stage=self.stage, findings=findings,
                      summary=summary, coverage=self.coverage, rules_version=RULES_VERSION,
                      sdk_version=SDK_VERSION)
        if not result['ok']:
            result['error'] = f"大厅地图检查发现 {summary['errors']} 个错误"
            codes = {item.get('code') for item in findings}
            result['code'] = ('release_contains_runtime_overlay' if 'release_contains_runtime_overlay' in codes
                              else 'check_failed')
        return result


class CheckFailed(ValueError):
    def __init__(self, report):
        self.details = report
        self.code = report['code']
        first = next(f for f in report['findings'] if f['severity'] == 'error')
        super().__init__(f"{report['error']}，{first['path']} {first['message']}")
