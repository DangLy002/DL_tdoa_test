"""Offline validation of *requested/logged* DL-TDoA config (not firmware readback)."""
import argparse
import ast
import json
import re
from pathlib import Path

COMMON = ('ChannelNumber', 'RangingRoundUsage', 'StsConfig', 'RframeConfig',
          'VendorId', 'StaticStsIv', 'PreambleCodeIndex', 'SfdId', 'SlotDuration',
          'RangingDuration', 'SlotsPerRr', 'DlTdoaRangingMethod',
          'DlTdoaTxTimestampConf', 'PsduDataRate', 'PrfMode', 'StsLength',
          'PreambleDuration', 'NumberOfStsSegments', 'ScheduleMode')


def parse_log(path):
    text = Path(path).read_text(encoding='utf-8')
    sessions = re.findall(r'^Initializing session (\d+)\.\.\.$', text, re.M)
    if len(sessions) != 1:
        raise ValueError(f'{path}: expected exactly one session initialization')
    values = {'session_id': int(sessions[0])}
    for name, raw in re.findall(r'^\s+(\w+) \(0x[0-9a-fA-F]+\):\s*(0x[0-9a-fA-F]+|\[[^\r\n]*\])\s*$', text, re.M):
        if name in values:
            raise ValueError(f'{path}: duplicate setting {name}')
        values[name] = ast.literal_eval(raw)
    for name in COMMON + ('DeviceMacAddress', 'DeviceRole', 'DlTdoaAnchorLocation'):
        if name not in values:
            raise ValueError(f'{path}: missing {name}')
    values['time_reference'] = values.get('DlTdoaTimeReferenceAnchor')
    values['round_zero_roles'] = re.findall(r'^\s+round 0\s*:\s*(initiator|responder)\s*$', text, re.M)
    values['destinations'] = [int(x, 16) for x in re.findall(r'^\s+round=0\s*, slot=NA\s*:\s*(0x[0-9a-fA-F]+)\s*$', text, re.M)]
    return values


def audit(paths):
    if len(paths) != 4:
        raise ValueError('Exactly four logs (A, B, C, D) are required')
    configs = [parse_log(p) for p in paths]
    errors = []
    for index, config in enumerate(configs):
        label = 'ABCD'[index]
        for key in ('session_id',) + COMMON:
            if config[key] != configs[0][key]:
                errors.append(f'{label}: {key}={config[key]!r}, A={configs[0][key]!r}')
        if config['DeviceRole'] != 7:
            errors.append(f'{label}: DeviceRole must be dt-anchor (7)')
        if config['DeviceMacAddress'] != [0xa1 + index, 0]:
            errors.append(f'{label}: unexpected DeviceMacAddress {config["DeviceMacAddress"]!r}')
        expected = ['initiator'] if index == 0 else ['responder']
        if config['round_zero_roles'] != expected:
            errors.append(f'{label}: round-zero role must be {expected}')
        if index == 0 and config['time_reference'] != 1:
            errors.append('A: missing enabled time reference')
        if index and config['time_reference'] not in (None, 0):
            errors.append(f'{label}: responder cannot be time reference')
        if config['DlTdoaAnchorLocation'] & 3 != 3:
            errors.append(f'{label}: expected relative coordinates present (location flag 3)')
    if configs[0]['destinations'] != [0xa2, 0xa3, 0xa4]:
        errors.append('A: round-zero destinations must be A2, A3, A4 in order')
    if errors:
        raise ValueError('Configuration audit failed:\n' + '\n'.join(errors))
    return {'status': 'consistent requested configuration',
            'limitations': ['Logs are SET inputs, NOT firmware GET/readback.',
                           'DlTdoaAnchorLocation is a packed integer; only its two presence/type flag bits are checked.',
                           'Absent responder time-reference setting does NOT prove firmware default.',
                           'Consistency does NOT establish iPhone OOB/PHY compatibility.'],
            'anchors': dict(zip('ABCD', configs))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('logs', nargs=4, type=Path, metavar='LOG')
    args = parser.parse_args()
    try:
        print(json.dumps(audit(args.logs), indent=2))
    except ValueError as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()

