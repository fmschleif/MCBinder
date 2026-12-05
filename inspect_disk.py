#!/usr/bin/env python3
"""Read-only MCBinder journal and disk inspection. No recovery writes."""
import argparse
import json
import os
from pathlib import Path
import sys

from filesystem import DiskFS  # initializes core import path
from dos2_write import audit_snapshot, capture_snapshot

DEFAULT_JOURNALS = Path(os.environ.get('XDG_STATE_HOME', Path.home()/'.local/state'))/'mcbinder/journals'


class ReadOnlyClient:
    """Expose only read methods to disk inspection code."""
    def __init__(self, client): self.client = client
    def read_sector(self, drive, sector): return self.client.read_sector(drive, sector)
    def read_sectors(self, drive, sector): return self.client.read_sectors(drive, sector)
    def read_chain_metadata(self, drive, sector): return self.client.read_chain_metadata(drive, sector)


def load_journal(path):
    path = Path(path)
    result = dict(path=str(path), state='invalid', issues=[], changes=[])
    if path.stat().st_size > 16 * 1024 * 1024:
        result['issues'].append('journal exceeds 16 MiB inspection limit')
        return result
    events = []
    for number, line in enumerate(path.read_text(encoding='utf8').splitlines(), 1):
        try:
            event = json.loads(line)
            if not isinstance(event, dict): raise ValueError('event must be an object')
            events.append(event)
        except (ValueError, TypeError) as exc:
            result['issues'].append(f'line {number}: damaged/truncated JSON: {exc}')
            break
    if not events or events[0].get('event') != 'prepared':
        result['issues'].append('missing prepared event')
        return result
    prepared = events[0]
    result.update(operation=prepared.get('operation', 'create'), name=prepared.get('name', prepared.get('old_name')),
                  drive=prepared.get('drive'), verified_steps=0, started_steps=0)
    try:
        if prepared.get('version') != 1: raise ValueError('unsupported journal version')
        if type(result['drive']) is not int or not 1 <= result['drive'] <= 8: raise ValueError('invalid drive')
        changes = prepared['changes']
        if not isinstance(changes, list) or not 1 <= len(changes) <= 1020: raise ValueError('invalid changes list')
        previous = {}
        for change in changes:
            n = change['sector']
            if type(n) is not int or not 4 <= n <= 1024: raise ValueError('invalid sector')
            before, after = bytes.fromhex(change['before']), bytes.fromhex(change['after'])
            if len(before) != 128 or len(after) != 128: raise ValueError('invalid sector image length')
            if n in previous and previous[n] != before: raise ValueError('discontinuous repeated-sector preimage')
            previous[n] = after
            result['changes'].append(dict(sector=n, role=change.get('role'), before=before, after=after))
    except (KeyError, ValueError, TypeError) as exc:
        result['issues'].append(f'invalid prepared record: {exc}')
        result['changes'] = []
        return result
    index = 0
    pending = None
    batch_index = None
    terminal = None
    for event in events[1:]:
        kind = event.get('event')
        if result.get('batch_failure') is not None and kind != 'failed':
            result['issues'].append('batch failure must terminate the transaction')
            break
        if terminal is not None:
            result['issues'].append('events after terminal record')
            break
        if kind == 'batch-start':
            numbers = event.get('sectors')
            if pending is not None or not isinstance(numbers, list) or not 2 <= len(numbers) <= 8 or any(type(n) is not int for n in numbers):
                result['issues'].append('invalid batch-start')
                break
            planned = result['changes'][index:index+len(numbers)]
            if len(planned) != len(numbers) or numbers != [c['sector'] for c in planned] or any(c['role'] != 'data' for c in planned) or numbers != list(range(numbers[0], numbers[0]+len(numbers))):
                result['issues'].append('batch differs from planned contiguous data changes')
                break
            batch_index = index
            pending = list(numbers)
            result['started_steps'] += len(numbers)
        elif kind == 'batch-failed':
            if pending is None or batch_index is None or event.get('verified') != index-batch_index or type(event.get('status')) is not int or not 1 <= event['status'] <= 255 or event.get('failed_sector') not in (None, pending[0]):
                result['issues'].append('invalid batch failure location')
                break
            result['batch_failure'] = {key: event.get(key) for key in ('verified', 'failed_sector', 'status')}
        elif kind in ('write-start', 'verified'):
            if index >= len(result['changes']):
                result['issues'].append('write event exceeds planned changes')
                break
            change = result['changes'][index]
            if event.get('sector') != change['sector'] or ('role' in event and event['role'] != change['role']):
                result['issues'].append('write event differs from planned order')
                break
            if kind == 'write-start':
                if pending is not None:
                    result['issues'].append('write started before previous verification')
                    break
                batch_index = None
                pending = [change['sector']]
                result['started_steps'] += 1
            else:
                if pending is None:
                    result['issues'].append('verification without write-start')
                    break
                index += 1
                result['verified_steps'] += 1
                pending.pop(0)
                if not pending: pending = None
        elif kind == 'complete':
            # Older rename/lock journals recorded completion directly after
            # successful readback, without a separate verified event.
            if result['operation'] in ('rename', 'lock', 'unlock') and len(result['changes']) == 1 and index == 0 and pending is not None:
                index = 1
                pending = None
                result['verified_steps'] = 1
                result['legacy_completion'] = True
            unchanged = event.get('unchanged') is True and not index and pending is None and all(c['before'] == c['after'] for c in result['changes'])
            if not unchanged and (pending is not None or index != len(result['changes'])):
                result['issues'].append('complete event without all verified changes')
            terminal = 'complete'
        elif kind == 'cancelled':
            if pending is not None or event.get('metadata_unchanged') is not True or any(c.get('role') != 'data' for c in result['changes'][:index]):
                result['issues'].append('unsafe cancellation: pending write or metadata already changed')
            terminal = 'cancelled'
        elif kind == 'failed':
            terminal = 'failed'
            result['failure'] = str(event.get('error', 'unspecified failure'))
        else:
            result['issues'].append(f'unknown event {kind!r}')
            break
    result['state'] = 'invalid' if result['issues'] else terminal or 'incomplete'
    if pending is not None:
        result['uncertain_sector'] = pending[0]
        result['uncertain_sectors'] = pending
    return result


def inspect_disk(client, drive, journal=None):
    if journal is not None and (journal['state'] == 'invalid' or journal.get('drive') != drive):
        raise ValueError('journal is invalid or belongs to a different drive number')
    client = ReadOnlyClient(client)
    result = dict(drive=drive, consistent=False, issues=[])
    try:
        sectors = capture_snapshot(client, drive, metadata_only=True)
        entries, free, _ = audit_snapshot(sectors)
        result.update(consistent=True, files=len(entries), free_sectors=len(free),
                      used_sectors=707-len(free))
    except (OSError, RuntimeError, ValueError) as exc:
        result['issues'].append(str(exc))
    if journal is not None:
        if journal['state'] == 'invalid' or journal.get('drive') != drive:
            raise ValueError('journal is invalid or belongs to a different drive number')
        by_sector = {}
        for change in journal['changes']:
            by_sector.setdefault(change['sector'], []).append(change)
        comparisons = []
        for n, changes in sorted(by_sector.items()):
            actual = client.read_sector(drive, n)
            if len(actual) != 128: raise ValueError(f'short sector {n} during journal comparison')
            before, after = changes[0]['before'], changes[-1]['after']
            if actual == before == after: match = 'unchanged'
            elif actual == after: match = 'final'
            elif actual == before: match = 'initial'
            elif any(actual == c['after'] for c in changes[:-1]): match = 'intermediate'
            else: match = 'other'
            comparisons.append(dict(sector=n, match=match))
        result['journal_state'] = journal['state']
        result['journal_comparison'] = comparisons
        result['comparison_note'] = 'Sector matches are evidence only: drive number does not identify media, and later transactions can legitimately change sectors.'
    result['scope'] = 'Directory, allocation and chain trailers; not a checksum of every file payload. No disk writes or repairs.'
    return result


def public_journal(journal):
    return {key: (len(value) if key == 'changes' else value) for key, value in journal.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='mode', required=True)
    journals = sub.add_parser('journals', help='inspect local journals without opening the serial device')
    journals.add_argument('path', type=Path, nargs='?', default=DEFAULT_JOURNALS)
    journals.add_argument('--json', action='store_true')
    disk = sub.add_parser('disk', help='check disk read-only; unmount first')
    source = disk.add_mutually_exclusive_group(required=True)
    disk.add_argument('--device')
    source.add_argument('--demo', action='store_true')
    source.add_argument('--image',type=Path)
    source.add_argument('--execute',action='store_true',help='Explicitly enable hardware access')
    disk.add_argument('--serial')
    disk.add_argument('--drive', type=int, choices=range(1, 9), default=2)
    disk.add_argument('--timeout', type=float, default=60)
    disk.add_argument('--journal', type=Path)
    disk.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.mode == 'journals':
            if args.path.is_dir(): paths = sorted(args.path.glob('*.jsonl'))
            else: paths = [args.path]
            reports = [public_journal(load_journal(path)) for path in paths]
            if args.json: print(json.dumps(reports, indent=2))
            else:
                for report in reports:
                    print(f"{report['state'].upper():10} {report['path']}")
                    print(f"  {report.get('operation', '?')} D{report.get('drive', '?')}: {report.get('name', '?')}; verified {report.get('verified_steps', 0)}/{report['changes']}")
                    for issue in report['issues']: print(f'  {issue}')
                    if 'failure' in report: print(f"  {report['failure']}")
                    if 'uncertain_sectors' in report: print(f"  unconfirmed sectors: {report['uncertain_sectors']}")
                    if 'batch_failure' in report: print(f"  batch failure: {report['batch_failure']}")
                print(f'{len(reports)} journal(s). COMPLETE records successful transactions at that time; it does not certify the disk now.')
            return 1 if any(r['state'] != 'complete' for r in reports) else 0
        journal = load_journal(args.journal) if args.journal else None
        if journal is not None and (journal['state'] == 'invalid' or journal.get('drive') != args.drive):
            raise ValueError('journal is invalid or belongs to a different drive number')
        from contextlib import ExitStack
        with ExitStack() as stack:
            if args.demo:
                from demo import DemoDisk
                client = DemoDisk()
            else:
                from lotharek.session import session
                client=stack.enter_context(session(image=args.image,execute=args.execute,device=args.device,serial=args.serial))
            report = inspect_disk(client, args.drive, journal)
        if args.json: print(json.dumps(report, indent=2))
        else:
            print(f"D{args.drive}: {'CONSISTENT' if report['consistent'] else 'CHECK FAILED'}")
            if report['consistent']: print(f"  {report['files']} files; {report['used_sectors']} used, {report['free_sectors']} free sectors")
            for issue in report['issues']: print(f'  {issue}')
            if 'journal_state' in report: print(f"  journal: {report['journal_state']}")
            for comparison in report.get('journal_comparison', []):
                print(f"  sector {comparison['sector']}: {comparison['match']}")
            if 'comparison_note' in report: print(report['comparison_note'])
            print(report['scope'])
        different = any(c['match'] not in ('final', 'unchanged') for c in report.get('journal_comparison', []))
        return 0 if report['consistent'] and not different and report.get('journal_state', 'complete') == 'complete' else 1
    except (OSError, RuntimeError, ValueError) as exc:
        print(f'MCBinder inspection: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
