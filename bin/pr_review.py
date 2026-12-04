#!/usr/bin/env python3
"""Review a PR's head with Codex or Claude and post the verdict as a PR comment, for the merge gate in guard.py.

  pr_review.py <pr> codex [--adversarial]   Codex's structured review through the vendored plugin (read-only sandbox)
  pr_review.py <pr> claude                  Claude Opus, read-only (bin/claude-review.sh)
  pr_review.py <pr> auto                    both; one unavailable needs the other PASS and passing full tests
                                            (pr_gate.required_reviews 1: only the vendor that did not write the PR,
                                            by head branch, codex/ = Codex's; the other runs only if it is unavailable)
  pr_review.py <pr> --owner-go "<words>"    the owner's merge order: records their words on the PR, merges that head
  pr_review.py <pr> --close [--followups F] after round two still blocks: tests pass, follow-ups filed, merged

<pr> is anything `gh pr view` accepts: a number, a URL or a branch. Run it from a checkout of the PR head, with gh
signed in. The comment starts "## Codex review", "## Codex adversarial review" or "## Claude review", names the head
commit, and ends with VERDICT: PASS or VERDICT: BLOCK; a new commit needs a new review. Codex passes only with
a completed structured approval. A P0/P1 finding or needs-attention verdict blocks. Claude requires a terminal
verdict.
Anything in the review text that looks like a secret (tokens, keys, private key blocks, a value after token/secret/
password/key =) is replaced by [REDACTED] before it is posted or printed, and the count is printed.
Exit 0 pass, 1 block, 3 incomplete. Auto records the configured full test result; only passing tests can satisfy fallback.
--owner-go and --close take --merge (default), --squash or --rebase, and exit 0 only once gh merged the PR. --owner-go
runs no review and no tests: the guard hook checks that the words are a whole sentence or clause the owner wrote in the
session.
--close needs reviews of two heads, the latest a BLOCK on an older head, a clean checkout at the head, and passing
full tests (pr_gate.test_commands); it files the leftovers as an issue, posts "## Agent-core review close", merges.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from typing import NamedTuple, Optional

CORE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault('AGENT_CORE_DIR', CORE)
sys.path.insert(0, os.path.join(CORE, 'claude', 'hooks'))
import common  # noqa: E402
sys.path.insert(0, os.path.join(CORE, 'bin'))
import review_worker  # noqa: E402

PLUGIN = os.path.join(CORE, 'vendor', 'codex-plugin-cc', 'plugins', 'codex', 'scripts')
GH = os.environ.get('AGENT_CORE_GH') or 'gh'
MAX_TEXT = 60000  # GitHub rejects comments over 65536 characters; the verdict line must always survive
REDACTED = '[REDACTED]'
# Match the complete literal after a credential name, including dots and quoted whitespace.
NAMED_SECRET = re.compile(
    r"""(?P<prefix>\b(?P<name>(?:[\w.-]{1,64}[_-]|[a-zA-Z]{1,32}(?=[A-Z])|(?i:api|access|refresh|client|private|db))?(?i:token|secret|password|passwd|key))\b["']?[ \t]*[:=][ \t\r\n]*)"""
    r"""(?:(?P<ticks>`{1,16})(?P<code>[\s\S]*?)(?:(?<!`)(?P=ticks)(?!`)|$)|"(?P<double>(?:\\.|[^"\\])*)(?:"|$)|'(?P<single>(?:\\.|[^'\\])*)(?:'|$)|(?P<bare>(?:\\[\s\S]|[^\s`\\]|\\$)+))""")

EVIDENCE_TITLE = '## Agent-core review availability'
EVIDENCE_MARK = 'AGENT_CORE_REVIEW_EVIDENCE_V1: '
RUN_MARK = 'AGENT_CORE_REVIEW_RUN_V1: '
RUN_TITLE = '## Agent-core review run'
# Standalone credential shapes which need no assignment name.
SECRET_PATTERNS = [
    (re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----'
                r'(?:.{0,10000}?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|(?:[ \t]*\n[A-Za-z0-9+/=]{20,}[ \t]*)*)', re.S),
     REDACTED),
    (re.compile(r'(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{20,}'), REDACTED),
    (re.compile(r'(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{20,}'), REDACTED),
    (re.compile(r'(?<![A-Za-z0-9])sk-(?:ant-)?[A-Za-z0-9_-]{20,}'), REDACTED),
    (re.compile(r'(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])'), REDACTED),
    (re.compile(r'(?<![A-Za-z0-9])xox[a-zA-Z]-[A-Za-z0-9-]{10,}'), REDACTED),
    (re.compile(r'\bbearer\s+[A-Za-z0-9._~+/=-]{20,}', re.I), 'Bearer ' + REDACTED),
    (re.compile(r'(?<=://)[^/\s:@]+:[^/\s@]+(?=@)'), REDACTED),
]


def sh(cmd, **kw):
    """subprocess.run that never raises for a missing program or a timeout: those come back as a failed result."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, **kw)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, '', 'command not found: %s' % cmd[0])
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, '', 'timed out: %s' % ' '.join(cmd[:3]))


class Review(NamedTuple):
    verdict: Optional[str]
    text: str
    unavailable: Optional[str] = None


SHORT_DIAGNOSTIC = 500  # longer output is a partial review, not a legacy CLI diagnostic
CLAUDE_EXPIRED_OAUTH = 'Failed to authenticate: OAuth session expired and could not be refreshed'
CODEX_STANDARD_FOCUS = (
    'Perform a standard PR review of the entire committed change. The blocking threshold is P0/P1 '
    '(critical/high severity). Use needs-attention for those findings. Report medium/low findings '
    'for follow-up and use approve if the review is complete and has no critical/high findings. '
    'Use incomplete if you could not finish reviewing the whole change.'
)


def unavailable_reason(text):
    """Legacy short Claude diagnostics only. Missing CLIs are checked independently; Codex requires typed errors."""
    patterns = {
        'quota': r"you['’]ve hit your (?:weekly|usage|session) limit|usage limit (?:reached|exceeded)|"
                 r"rate limit (?:reached|exceeded)|credit balance is too low|insufficient (?:credits|quota)",
        'auth': r'not (?:logged|signed) in|please (?:log|sign) in|authentication failed|unauthorized.*(?:401|sign in)',
        'service': r'(?:service|server) (?:is )?unavailable|(?:selected|requested) model is at capacity\b|'
                   r'overloaded_error|HTTP (?:502|503|504)\b',
    }
    return next((reason for reason, pattern in patterns.items() if re.search(pattern, text, re.I)), None)


def typed_claude_failure(stderr):
    """The compact JSON diagnostic bin/claude-review.sh prints for a failed `claude -p --output-format json`, or None."""
    for line in reversed(stderr.strip().splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get('type') == 'result' and 'terminal_reason' in data:
            return data
    return None


def claude_diagnostic_reason(message):
    """The CLI's expired OAuth diagnostic must be the whole message, even in a short failed run."""
    if CLAUDE_EXPIRED_OAUTH in message:
        return 'auth' if message == CLAUDE_EXPIRED_OAUTH else None
    return unavailable_reason(message)


def claude_typed_reason(failure):
    """Outage reason from typed fields; anything else (bad model, bad request, budget or turn limits) fails closed."""
    if failure.get('terminal_reason') != 'api_error' or failure.get('is_error') is not True:
        return None
    status = failure.get('api_error_status')
    if type(status) is not int:
        return None
    if status == 429:
        return 'quota'
    if status == 401:
        return 'auth'  # not 403: that is also a permission denial (a model tier the account may not use), which holds
    if status in (500, 502, 503, 504, 529):
        return 'service'
    return None


def has_blocking_output(text):
    """An interrupted review may have already found a blocker; an outage cannot erase it."""
    return bool(re.search(r'\[P[01]\]|^VERDICT:\s*BLOCK\s*$', text, re.M))


def diagnostic(text, tail=True):
    """Redact complete credential values before a diagnostic limit can discard their identifying prefix."""
    text, _ = redact(text)
    return text[-2000:] if tail else text[:2000]


def codex_error_reason(error):
    """Known app-server error codes survive even when native review stdout/stderr are empty."""
    if not isinstance(error, dict):
        return None
    codes = [error.get('code'), error.get('type'), error.get('codexErrorInfo')]
    known = {'quota': {'usage_limit_reached', 'usageLimitExceeded', 'rateLimitExceeded', 'rate_limit_exceeded',
                       'rate_limit_error', 'insufficient_quota'},
             'auth': {'unauthorized', 'authentication_error', 'invalid_api_key'},
             'service': {'service_unavailable', 'server_overloaded', 'overloaded_error'}}
    return next((reason for reason, values in known.items()
                 if any(isinstance(code, str) and code in values for code in codes)), None)


def claude_error_reason(stderr):
    """Only a typed API error on the CLI error stream establishes an outage; prose and wrapped model text do not."""
    try:
        error = json.loads(stderr)
    except (ValueError, TypeError):
        return None
    return codex_error_reason(error.get('error')) if isinstance(error, dict) and error.get('type') == 'error' else None


def codex_blocking_result(found, text):
    """Keep an admitted blocker even when the response is partial or contradicts itself."""
    if has_blocking_output(text) or re.search(
            r'(?<!\\)"(?:verdict"\s*:\s*"needs-attention|severity"\s*:\s*"(?:critical|high))"', text):
        return True
    if not isinstance(found, dict):
        return False
    findings = found.get('findings')
    return (found.get('verdict') == 'needs-attention' or has_blocking_output(str(found.get('summary') or ''))
            or isinstance(findings, list) and any(
                isinstance(finding, dict) and finding.get('severity') in ('critical', 'high')
                for finding in findings))


def valid_codex_finding(finding):
    if not isinstance(finding, dict) or set(finding) != {
            'severity', 'title', 'body', 'file', 'line_start', 'line_end', 'confidence', 'recommendation'}:
        return False
    return (finding['severity'] in ('critical', 'high', 'medium', 'low')
            and all(isinstance(finding[key], str) and finding[key].strip() for key in ('title', 'body', 'file'))
            and isinstance(finding['recommendation'], str)
            and type(finding['line_start']) is int and type(finding['line_end']) is int
            and 0 < finding['line_start'] <= finding['line_end']
            and type(finding['confidence']) in (int, float) and 0 <= finding['confidence'] <= 1)


def codex_approved(found, text):
    if not isinstance(found, dict) or set(found) != {'verdict', 'summary', 'findings', 'next_steps'}:
        return False
    summary = found['summary']
    if (found['verdict'] != 'approve' or not isinstance(summary, str) or not summary.strip()
            or not isinstance(found['findings'], list) or not all(map(valid_codex_finding, found['findings']))
            or not isinstance(found['next_steps'], list)
            or not all(isinstance(step, str) and step.strip() for step in found['next_steps'])):
        return False
    if re.search(r"\b(?:(?:could not|couldn['’]t|unable to|did not) (?:complete|finish|perform) "
                 r"(?:(?:this|the|a|an|full) )*review|review (?:is|was) incomplete)\b", summary, re.I):
        return False
    try:
        return json.loads(text) == found
    except ValueError:
        return False


def codex_review(base, adversarial):
    """PASS needs successful completion; partial blocking findings still produce a durable BLOCK."""
    companion = os.path.join(PLUGIN, 'codex-companion.mjs')
    if not os.path.isfile(companion):
        return Review(None, 'the Codex plugin is missing at %s' % PLUGIN)
    for tool in ('node', 'codex'):
        if not shutil.which(tool):
            return Review(None, '%s CLI not found on PATH' % tool, 'missing_cli' if tool == 'codex' else None)
    cmd = ['node', companion, 'adversarial-review', '--wait', '--json', '--base', base]
    if not adversarial:
        cmd += [CODEX_STANDARD_FOCUS]
    try:
        out = sh(cmd, timeout=1800, stdin=subprocess.DEVNULL)
    finally:
        sh(['node', os.path.join(PLUGIN, 'session-lifecycle-hook.mjs'), 'SessionEnd'], timeout=60,
           input=json.dumps({'cwd': os.getcwd(), 'hook_event_name': 'SessionEnd'}))
    try:
        data = json.loads(out.stdout)
    except ValueError:
        text = (out.stdout + '\n' + out.stderr).strip()
        if codex_blocking_result(None, text):
            return Review('BLOCK', 'Interrupted Codex review contains blocking findings:\n' + text)
        return Review(None, diagnostic(text))
    if not isinstance(data, dict) or not isinstance(data.get('codex'), dict):
        if codex_blocking_result(data, out.stdout + '\n' + out.stderr):
            return Review('BLOCK', 'Malformed Codex review contains blocking findings:\n' + out.stdout)
        return Review(None, diagnostic(json.dumps(data), tail=False))
    provider = data['codex']
    raw_text = provider.get('stdout')
    text = raw_text.strip() if isinstance(raw_text, str) else ''
    found = data.get('result')
    status = provider.get('status')
    structured = provider.get('error')
    error = str(provider.get('stderr') or out.stderr or '').strip()
    if isinstance(structured, dict):
        error = (error + '\n' + json.dumps(structured, ensure_ascii=False)).strip()
    complete = out.returncode == 0 and type(status) is int and status == 0 and structured is None
    if codex_blocking_result(found, text + '\n' + error):
        evidence = text or (json.dumps(found, indent=1) if isinstance(found, dict) else '')
        if not complete:
            evidence = 'Interrupted Codex review contains blocking findings:\n' + evidence + '\n' + error
        return Review('BLOCK', evidence.strip() or error)
    if not complete:
        reason = None
        if type(status) is int and status != 0 and out.returncode != 124:
            reason = codex_error_reason(structured)
        return Review(None, diagnostic(error or text), reason)
    if data.get('parseError') is None and codex_approved(found, text):
        return Review('PASS', json.dumps(found, indent=1, ensure_ascii=False))
    return Review(None, diagnostic('Codex returned no valid structured approval.\n' + (text or error), tail=False))


def claude_review(base):
    if not shutil.which('claude'):
        return Review(None, 'claude CLI not found on PATH', 'missing_cli')
    out = sh(['bash', os.path.join(CORE, 'bin', 'claude-review.sh'), base], timeout=1800,
             stdin=subprocess.DEVNULL)
    text = re.sub(r'(?:^|\n)\(saved to [^\n]*\)\s*$', '', out.stdout.strip()).strip()
    verdict = {0: 'PASS', 1: 'BLOCK'}.get(out.returncode)
    if verdict and text.rsplit('\n', 1)[-1] != 'VERDICT: ' + verdict:
        verdict = None
    if verdict is None and has_blocking_output(text + '\n' + out.stderr):
        return Review('BLOCK', 'Interrupted Claude review contains blocking findings:\n' + text + '\n' + out.stderr)
    # A successful review mentioning a quota or outage is still an actual review, and so is a long partial one:
    # a typed failure line from claude-review.sh decides first; for older CLIs only a short text diagnostic is classified.
    diag = text or out.stderr.strip()
    reason = None
    if out.returncode == 4:
        typed = typed_claude_failure(out.stderr)
        if typed is not None:
            reason = claude_typed_reason(typed)
            # A CLI-built failure (a subscription limit, an older CLI's JSON) has no API status: its short message
            # is classified like the text-mode prose. An actual API status (404, 400) is final and fails closed.
            # Budget, turn and completed results stay final, and only a short message counts (stdout holds the
            # full result; the typed line's copy is cut at 500 characters).
            message = text or str(typed.get('result') or '')
            if (reason is None and typed.get('is_error') is True and typed.get('api_error_status') is None
                    and typed.get('terminal_reason') in (None, '', 'api_error') and len(message) <= SHORT_DIAGNOSTIC):
                reason = claude_diagnostic_reason(message)
        else:
            # Older typed stderr errors count at any length; only the prose fallback is capped, so a long partial
            # review or JSON model prose is never read as a diagnostic.
            reason = claude_error_reason(out.stderr) if not text else None
            if reason is None and len(diag) <= SHORT_DIAGNOSTIC and not diag.startswith(('{', '[')):
                reason = claude_diagnostic_reason(diag)  # older CLI: short plain diagnostic
    if verdict is not None:
        text = re.sub(r'\nVERDICT: (PASS|BLOCK)\s*$', '', text)
    return Review(verdict, text or diagnostic(out.stderr.strip()), reason)


def redact(text):
    """(text with everything that looks like a secret replaced by [REDACTED], how many were replaced). A review is
    written by a model that has read the whole diff, so it can quote a token the diff contains."""
    total = 0
    def named(match):
        nonlocal total
        group = match.lastgroup
        value = match.group(group)
        name = match['name'].lower()
        if value == REDACTED:
            return match[0]
        if group == 'bare':
            if name in ('key', 'token') and re.fullmatch(r"[A-Za-z_][\w.]*\.get\(['\"][^'\"]+['\"]\)", value):
                return match[0]
            if name == 'key' and re.fullmatch(r"(?:[\w.-]+/)+[\w.-]+\.(?:py|tsx?|jsx?)", value.rstrip('.')):
                return match[0]
        total += 1
        start, end = match.span(group)
        return match[0][:start - match.start()] + REDACTED + match[0][end - match.start():]
    for pattern, replacement in SECRET_PATTERNS:
        text, n = pattern.subn(replacement, text)
        total += n
    text = NAMED_SECRET.sub(named, text)
    return text, total


def verdict_comment(title, head, text, verdict, run_id=None):
    """The PR comment body the merge gate reads: title line, the head commit, the review, the verdict as the last line."""
    text, _ = redact(text.strip())  # redact complete tokens before a length cut can hide their shape
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT].rstrip() + '\n\n[review truncated to fit the GitHub comment limit]'
    attempt = '\nrun: ' + run_id if run_id else ''
    return '## %s\nhead: %s%s\n\n%s\n\nVERDICT: %s\n' % (title, head, attempt, text, verdict)



def parse_args(argv):
    """(pr, who, adversarial), or None when the arguments are not valid."""
    flags = [a for a in argv if a.startswith('-')]
    rest = [a for a in argv if not a.startswith('-')]
    if len(rest) != 2 or rest[1] not in ('codex', 'claude', 'auto') or set(flags) - {'--adversarial'}:
        return None
    if '--adversarial' in flags and rest[1] != 'codex':
        return None
    return rest[0], rest[1], '--adversarial' in flags


def metadata(pr):
    out = sh([GH, 'pr', 'view', pr, '--json', 'number,baseRefName,baseRefOid,headRefOid,headRefName,url'],
             timeout=60)
    if out.returncode:
        raise ValueError('gh pr view failed: ' + out.stderr.strip())
    try:
        data = json.loads(out.stdout)
        if (not isinstance(data, dict) or not isinstance(data.get('number'), int) or
                not re.fullmatch(r'[0-9a-f]{40}', data.get('baseRefOid', '')) or
                not re.fullmatch(r'[0-9a-f]{40}', data.get('headRefOid', '')) or
                not isinstance(data.get('baseRefName'), str) or not data['baseRefName'] or
                not str(data.get('url', '')).startswith('https://')):
            raise ValueError()
        return data
    except (ValueError, TypeError):
        raise ValueError('gh pr view returned invalid PR metadata') from None


def unchanged(pr, expected):
    """Check tracked source and both local and remote heads before and after long-running work."""
    head = sh(['git', 'rev-parse', 'HEAD'])
    dirty = sh(['git', 'status', '--porcelain', '--untracked-files=normal'])
    if head.returncode or dirty.returncode or head.stdout.strip() != expected['headRefOid'] or dirty.stdout.strip():
        raise ValueError('the checkout must be clean and at the unchanged PR head')
    current = metadata(pr)
    if any(current[k] != expected[k] for k in ('headRefOid', 'baseRefName', 'baseRefOid', 'number', 'url')):
        raise ValueError('the PR head, base or repository changed during the run')


def comment_on(url, body):
    """Post body as a comment on the PR at url; ValueError when gh refuses."""
    with tempfile.NamedTemporaryFile('w', suffix='.md', delete=False) as fh:
        fh.write(body)
    try:
        posted = sh([GH, 'pr', 'comment', url, '--body-file', fh.name], timeout=60)
    finally:
        os.unlink(fh.name)
    if posted.returncode:
        raise ValueError('posting the comment failed: ' + posted.stderr.strip())


def publish_body(pr, expected, body):
    """Publish already prepared prose or an explicitly serialized record. Model text never chooses its path."""
    unchanged(pr, expected)
    comment_on(expected['url'], body)
    print(body)


VERDICT_SHAPE = re.compile(r'(## [^\n]*\nhead: [0-9a-f]{40}\n(?:run: [0-9a-f-]+\n)?)([\s\S]*?)(\n\nVERDICT: (?:PASS|BLOCK)\n)\Z')


def redact_comment(body):
    """Redact a comment for posting. In a verdict comment only the review prose is redacted, so an unclosed
    `token: ` near its end cannot swallow the head, run or VERDICT line the gate reads."""
    shaped = VERDICT_SHAPE.fullmatch(body)
    if not shaped:
        return redact(body)
    prose, count = redact(shaped.group(2))
    return shaped.group(1) + prose + shaped.group(3), count


def post_comment(pr, expected, body):
    body, count = redact_comment(body)
    print('pr_review: redacted %d secret-like string(s) before posting' % count)
    publish_body(pr, expected, body)


def publish(url, body):
    """Post body on the PR at url, redacted. The owner's order posts without publish_body's unchanged() check: it does
    not depend on the checkout."""
    body, count = redact_comment(body)
    print('pr_review: redacted %d secret-like string(s) before posting' % count)
    comment_on(url, body)


def public_test_command(command):
    """Bound argv cannot be redacted without changing the command the gate checks."""
    if (not isinstance(command, list) or not command or not all(isinstance(arg, str) for arg in command)
            or any(arg.startswith('-') and NAMED_SECRET.fullmatch(arg.lstrip('-').split('=', 1)[0] + '="x"')
                   for arg in command) or redact(json.dumps(command))[1]):
        raise ValueError('configured full test command contains credential-like arguments; use an offline command without embedded credentials')
    return command


def post_record(pr, expected, title, marker, record, detail=''):
    if not isinstance(record, dict):
        raise ValueError('review receipt must be an object')
    tests = record.get('tests')
    if isinstance(tests, dict) and 'command' in tests:
        public_test_command(tests['command'])
    encoded = json.dumps(record, separators=(',', ':'))
    if redact(encoded)[1]:
        raise ValueError('review receipt contains credential-like bound data; remove embedded credentials before publishing')
    detail, count = redact(detail)
    body = title + '\n' + marker + encoded + '\n'
    if detail:
        body += '\n' + detail[:4000] + '\n'
    print('pr_review: redacted %d secret-like string(s) before posting' % count)
    publish_body(pr, expected, body)


def post_run(pr, expected, record):
    post_record(pr, expected, RUN_TITLE, RUN_MARK, record)


def post_availability(pr, expected, record, detail):
    post_record(pr, expected, EVIDENCE_TITLE, EVIDENCE_MARK, record, detail)


NODE_TAP_HEADER = re.compile(r'^TAP version 13$', re.M)
NODE_TAP_SUMMARY = re.compile(
    r'^1\.\.([0-9]+)\n# tests ([0-9]+)\n# suites ([0-9]+)\n# pass ([0-9]+)\n# fail ([0-9]+)\n'
    r'# cancelled ([0-9]+)\n# skipped ([0-9]+)\n# todo ([0-9]+)\n# duration_ms [0-9]+(?:\.[0-9]+)?$', re.M)


def node_tap_count(text):
    """Count only Node TAP passes. The plan counts top-level entries, including suites."""
    header = NODE_TAP_HEADER.search(text)
    if not header:
        return None
    report = text[header.end():]
    summaries = list(NODE_TAP_SUMMARY.finditer(report))
    if NODE_TAP_HEADER.search(report) or len(summaries) != 1:
        return 0
    summary = summaries[0]
    plan, tests, suites, passed, failed, cancelled, skipped, todo = map(int, summary.groups())
    body = report[:summary.start()]
    entries = re.findall(r'^(?:not )?ok ([0-9]+)(?: - |$)', body, re.M)
    unreported_failure = re.search(r'^[ \t]*not ok [0-9]+\b(?![^\n]*[ \t]# TODO(?:[ \t]|$))', body, re.M)
    if (failed or cancelled or not passed or tests != passed + skipped + todo
            or unreported_failure or not 0 < plan <= tests + suites or len(entries) != plan
            or any(int(number) != index for index, number in enumerate(entries, 1))):
        return 0
    return passed


def test_count(text):
    """Recognize completed unittest, pytest, Jest/Vitest and Node TAP reports."""
    summaries = re.findall(r'^Ran (\d+) tests? in [^\n]*\n(?:[ \t]*\n)?'
                           r'(OK|FAILED)(?: \(([^)\n]*)\))?[ \t]*$', text, re.M)
    if len(re.findall(r'^Ran \d+ tests? in ', text, re.M)) != len(summaries):
        return 0  # an interrupted unittest summary invalidates the run even alongside another report
    counts = []
    if summaries:
        for total, outcome, details in summaries:
            if outcome != 'OK':
                return 0
            excluded = 0
            for item in details.split(','):
                key, _, value = item.strip().partition('=')
                if key in ('skipped', 'expected failures'):
                    if not value.isdigit():
                        return 0
                    excluded += int(value)
            counts.append(max(0, int(total) - excluded))
    tap = node_tap_count(text)
    if tap is not None:
        return tap
    if summaries:
        return sum(counts)
    for pattern in (r'^[= \t]*(\d+) passed(?:, \d+ (?:skipped|deselected|xfailed|warnings?))* in [\d.]+s(?: \(\d+:\d{2}(?::\d{2})?\))?[= \t]*$',
                    r'^[ \t]*Tests:[ \t]+(?:\d+ skipped, )?(\d+) passed, \d+ total[ \t]*$',
                    r'^[ \t]*Tests[ \t]+(\d+) passed(?: \| \d+ skipped)? \(\d+\)[ \t]*$'):
        counts.extend(int(n) for n in re.findall(pattern, text, re.M))
    return max(counts, default=0)


def checkout_root():
    root = sh(['git', 'rev-parse', '--show-toplevel'], timeout=60)
    path = root.stdout.strip()
    if root.returncode or not os.path.isabs(path) or not os.path.isdir(path):
        raise ValueError('could not resolve the Git checkout root for the full tests')
    return path


def run_tests(command, slug, head):
    root = checkout_root()
    out = review_worker.execute(root, slug, command, head)
    text = out.stdout + out.stderr
    print(text)
    count = test_count(text)
    return {'status': 'PASS' if out.returncode == 0 and count > 0 else 'FAIL', 'count': count,
            'command': command, 'exit_code': out.returncode}


def repository_identity(url):
    """The host and repository behind a standard HTTPS or SSH Git URL; reject helpers and ambiguous aliases."""
    matched = re.fullmatch(r'(?:https://|ssh://(?:[A-Za-z0-9_.-]+@)?)([A-Za-z0-9.-]+)(?::[0-9]+)?/'
                           r'([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/?', url)
    if not matched:
        matched = re.fullmatch(r'(?:[A-Za-z0-9_.-]+@)?([A-Za-z0-9.-]+):'
                               r'([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)', url)
    if not matched:
        return None
    host, owner, repo = matched.groups()
    return host.lower(), owner.lower(), repo.removesuffix('.git').lower()


def fetch_base(meta):
    """Fetch the upstream PR base object. A fork's origin and its branch names are not authoritative."""
    url = re.fullmatch(r'(https://[A-Za-z0-9.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/[0-9]+', meta.get('url', ''))
    oid = meta.get('baseRefOid')
    if not url or not isinstance(oid, str) or not re.fullmatch(r'[a-f0-9]{40}', oid):
        raise ValueError('invalid PR repository or base commit')
    upstream = url[1] + '.git'
    identity = repository_identity(upstream)
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
    transport = dict(stdin=subprocess.DEVNULL, env=env)
    candidates = []
    remotes = sh(['git', 'remote'], timeout=10, **transport)
    for name in remotes.stdout.splitlines() if not remotes.returncode else []:
        configured = sh(['git', 'remote', 'get-url', '--all', '--', name], timeout=10, **transport)
        if not configured.returncode:
            candidates.extend(u for u in configured.stdout.splitlines() if repository_identity(u) == identity)
    # Keep the checkout's authenticated SSH transport, while a fork's origin never substitutes for the upstream.
    candidates.sort(key=lambda u: u.startswith('https://'))
    candidates = list(dict.fromkeys(candidates + [upstream]))
    for target in candidates:
        fetched = sh(['git', 'fetch', '-q', '--no-tags', '--no-recurse-submodules', target, oid],
                     timeout=120, **transport)
        if fetched.returncode:
            continue
        resolved = sh(['git', 'rev-parse', '--verify', 'FETCH_HEAD^{commit}'], timeout=10, **transport)
        if resolved.returncode or resolved.stdout.strip() != oid:
            raise ValueError('fetched commit does not match the upstream PR base')
        return oid
    raise ValueError('could not fetch the PR base: ' + fetched.stderr.strip())


def persisted_blockers(pr, meta):
    """A provider outage cannot supersede a blocking review already on this exact head."""
    out = sh([GH, 'pr', 'view', meta['url'], '--json', 'comments,headRefOid,baseRefName,baseRefOid'], timeout=60)
    if out.returncode:
        raise ValueError('could not verify the persisted review verdicts')
    try:
        data = json.loads(out.stdout)
        if (not isinstance(data, dict) or not isinstance(data.get('comments'), list)
                or any(data.get(key) != meta[key] for key in ('headRefOid', 'baseRefName', 'baseRefOid'))):
            raise ValueError()
    except (TypeError, AttributeError, ValueError):
        raise ValueError('persisted reviews do not describe the current PR') from None
    from guard import _listed, review_verdict
    authors = {name.lstrip('@').lower() for name in _listed((common.config().get('pr_gate') or {}).get('reviewers'))}
    if not authors:
        login = sh([GH, 'api', 'user', '--jq', '.login'], timeout=60)
        if login.returncode or not login.stdout.strip():
            raise ValueError('could not verify the signed-in review author')
        authors = {login.stdout.strip().lower()}
    return [name for name in ('Codex', 'Claude')
            if review_verdict(data, name, meta['headRefOid'], authors) == 'BLOCK']



def required_first(base, head_ref):
    """One-review policy: the vendor that did not write the PR reviews alone; the other runs only when it is unavailable."""
    runners = {'Codex': lambda: codex_review(base, False), 'Claude': lambda: claude_review(base)}
    required = common.required_reviewer(head_ref)
    results = {required: runners[required]()}
    fallback = (common.config().get('pr_gate') or {}).get('allow_single_on_unavailable') is True
    if not results[required].verdict and results[required].unavailable and fallback:  # else it could not open the gate
        other = 'Codex' if required == 'Claude' else 'Claude'
        results[other] = runners[other]()
    return results


ENDING_METHODS = ('--merge', '--squash', '--rebase')
MAX_WORDS = 500


class Ending(NamedTuple):
    kind: str  # 'owner-go' or 'close'
    pr: str
    words: Optional[str] = None
    followups: Optional[str] = None
    method: str = 'merge'


def wants_ending(argv):
    return any(a == '--close' or a == '--owner-go' or a.startswith('--owner-go=') for a in argv)


def parse_ending(argv):
    """The Ending the arguments ask for, or None when they are not valid. `--owner-go` takes the next argument whole,
    whatever it starts with, and only that exact spelling counts: guard.py reads the same words before the command runs."""
    pos, words, followups, methods, close, k = [], None, None, [], False, 0
    while k < len(argv):
        a = argv[k]
        flag, joined, value = a.partition('=')
        if flag in ('--owner-go', '--followups'):
            if not joined:  # the value is the next argument, whatever it starts with
                if k + 1 >= len(argv):
                    return None
                value, k = argv[k + 1], k + 1
            if (words if flag == '--owner-go' else followups) is not None:
                return None
            words, followups = (value, followups) if flag == '--owner-go' else (words, value)
        elif a == '--close':
            close = True
        elif a in ENDING_METHODS:
            methods.append(a[2:])
        elif a.startswith('-'):
            return None
        else:
            pos.append(a)
        k += 1
    if len(pos) != 1 or len(methods) > 1 or close == (words is not None) or (followups is not None and not close):
        return None
    return Ending('close' if close else 'owner-go', pos[0], words, followups, methods[0] if methods else 'merge')


def merge_pr(url, method, head):
    """gh pr merge pinned to head, so a push after the checks cannot slip into the merge."""
    out = sh([GH, 'pr', 'merge', url, '--' + method, '--match-head-commit', head], timeout=120)
    if out.returncode:
        raise ValueError('gh pr merge failed: ' + (out.stderr.strip() or out.stdout.strip() or 'no output'))


def owner_go(pr, words, method):
    """The owner's merge order: put their words on the PR, then merge that exact head. Whether the words are really the
    owner's is checked by guard.py before this runs; nothing here looks at reviews, tests or check runs."""
    words = words.strip()
    if not words or len(words) > MAX_WORDS:
        print("pr_review: --owner-go needs the owner's words, 1 to %d characters" % MAX_WORDS)
        return 3
    quoted, _ = redact(' '.join(words.split()))
    try:
        meta = metadata(pr)
        head = meta['headRefOid']
        record = {'head': head, 'base': meta['baseRefName'], 'base_oid': meta['baseRefOid']}
        publish(meta['url'], '## Owner merge order\nhead: %s\n\n%s ordered this merge in the agent session:\n> %s\n\n'
                'AGENT_CORE_OWNER_GO_V1: %s\n' % (head, common.user(), quoted, json.dumps(record, separators=(',', ':'))))
        merge_pr(meta['url'], method, head)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print('pr_review: ' + diagnostic(str(exc)))
        return 3
    print("pr_review: merged PR #%d at %s on %s's order" % (meta['number'], head[:12], common.user()))
    return 0


def trusted_authors():
    """Logins whose verdict comments count: pr_gate.reviewers, else the signed-in gh user (as persisted_blockers)."""
    from guard import _listed
    authors = {name.lstrip('@').lower() for name in _listed((common.config().get('pr_gate') or {}).get('reviewers'))}
    if not authors:
        login = sh([GH, 'api', 'user', '--jq', '.login'], timeout=60)
        if login.returncode or not login.stdout.strip():
            raise ValueError('could not verify the signed-in review author')
        authors = {login.stdout.strip().lower()}
    return authors


def review_history(meta):
    """[(reviewer, head, verdict, comment url)] for every trusted verdict comment on the PR, oldest first. The verdict is
    read by guard.review_verdict, the same reader the merge gate uses; a comment of an automatic run is read under its own
    run id, because this is the history of what was reviewed and not the question whether a run still counts."""
    out = sh([GH, 'pr', 'view', meta['url'], '--json', 'comments,headRefOid,baseRefName,baseRefOid,number,url'], timeout=60)
    if out.returncode:
        raise ValueError('could not read the review history: ' + diagnostic(out.stderr.strip()))
    try:
        data = json.loads(out.stdout)
        if (not isinstance(data, dict) or not isinstance(data.get('comments'), list)
                or any(data.get(key) != meta[key] for key in ('headRefOid', 'baseRefName', 'baseRefOid'))):
            raise ValueError()
    except (TypeError, AttributeError, ValueError):
        raise ValueError('the review history does not describe the current PR') from None
    authors = trusted_authors()
    from guard import review_verdict
    found = []
    for comment in data['comments']:
        lines = str((comment or {}).get('body') or '').lstrip().splitlines()
        title = re.fullmatch(r'## (Codex|Claude)(?: adversarial)? review', lines[0]) if lines else None
        shaped = re.fullmatch(r'head: ([0-9a-f]{40})', lines[1]) if len(lines) > 1 else None
        if not title or not shaped:
            continue
        run = re.fullmatch(r'run: ([0-9a-f-]+)', lines[2]) if len(lines) > 2 else None
        verdict = review_verdict({'comments': [comment]}, title[1], shaped[1], authors, run_id=run[1] if run else None)
        if verdict:
            found.append((title[1], shaped[1], verdict, str(comment.get('url') or '')))
    return found


def follow_up_body(path, number, blocked, head, count, links):
    """The issue text for the leftovers: the file's content, or a sentence on what happened and the review links."""
    if path is not None:
        try:
            with open(os.path.expanduser(path), encoding='utf-8', errors='replace') as fh:
                text = fh.read().strip()
        except OSError as exc:
            raise ValueError('cannot read the follow-ups file: %s' % exc.strerror) from None
        if not text:
            raise ValueError('the follow-ups file is empty')
        text, _ = redact(text)
        return text[:MAX_TEXT] + '\n'
    lines = ['Round two of the review of PR #%d still blocked at %s. The blockers were fixed in %s and merged with %d '
             'passing tests.' % (number, blocked[:12], head[:12], count), '']
    lines += ['- ' + link for link in links] + ([''] if links else [])
    lines.append('Anything in those reviews that was not fixed is tracked in this issue.')
    return '\n'.join(lines) + '\n'


def file_issue(slug, number, body):
    """Open the follow-up issue and return its URL."""
    with tempfile.NamedTemporaryFile('w', suffix='.md', delete=False) as fh:
        fh.write(body)
    try:
        out = sh([GH, 'issue', 'create', '-R', slug, '--title', 'Follow-ups from the review of PR #%d' % number,
                  '--body-file', fh.name], timeout=60)
    finally:
        os.unlink(fh.name)
    url = re.findall(r'https?://\S+/issues/[0-9]+', out.stdout)
    if out.returncode or not url:
        raise ValueError('filing the follow-up issue failed: ' + diagnostic(out.stderr.strip() or out.stdout.strip()))
    return url[-1]


def close_review(pr, followups, method):
    """Merge after review round two still blocks, once what blocked is fixed and the full tests pass. Every check comes
    before the first post, so a refusal leaves nothing on GitHub."""
    try:
        meta = metadata(pr)
        unchanged(pr, meta)
        head, url = meta['headRefOid'], meta['url']
        slug = '/'.join(url.split('/')[3:5])
        history = review_history(meta)
        rounds = list(dict.fromkeys(entry[1] for entry in history))
        if len(rounds) < 2:
            raise ValueError('only %d head(s) carry a review verdict; --close is for after round two' % len(rounds))
        if history[-1][2] != 'BLOCK' or history[-1][1] == head:
            raise ValueError('the latest review verdict must be a BLOCK on an older head, with the fix pushed after it')
        if any(verdict == 'BLOCK' for _, reviewed, verdict, _ in history if reviewed == head):
            raise ValueError('the current head carries a BLOCK verdict')
        blocked = history[-1][1]
        command = common.review_test_command(slug)
        if command is None:
            raise ValueError('pr_gate.test_commands has no entry for ' + slug)
        public_test_command(command)
        links = [link for _, _, _, link in history if link]
        follow_up_body(followups, meta['number'], blocked, head, 0, links)  # an unreadable file stops before the tests
        tests = run_tests(command, slug, head)
        if tests['status'] != 'PASS' or tests['count'] <= 0:
            raise ValueError('the full tests did not pass (exit %s, %d counted)' % (tests['exit_code'], tests['count']))
        unchanged(pr, meta)
        issue = file_issue(slug, meta['number'], follow_up_body(followups, meta['number'], blocked, head,
                                                                tests['count'], links))
        record = {'head': head, 'base': meta['baseRefName'], 'base_oid': meta['baseRefOid'], 'blocked_head': blocked,
                  'rounds': len(rounds), 'tests': tests, 'issue': issue}
        encoded = json.dumps(record, separators=(',', ':'))
        if redact(encoded)[1]:
            raise ValueError('the close record contains credential-like data; remove it before publishing')
        publish(url, '## Agent-core review close\nhead: %s\n\nRound two still blocked at %s. The blockers were fixed in '
                'this head, the full tests pass (%d), and the rest is in %s.\n\nAGENT_CORE_REVIEW_CLOSE_V1: %s\n'
                % (head, blocked[:12], tests['count'], issue, encoded))
        merge_pr(url, method, head)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print('pr_review: ' + diagnostic(str(exc)))
        return 3
    print('pr_review: merged PR #%d at %s; follow-ups in %s' % (meta['number'], head[:12], issue))
    return 0


def main(argv):
    if wants_ending(argv):
        ending = parse_ending(argv)
        if not ending:
            print(__doc__)
            return 3
        if ending.kind == 'owner-go':
            return owner_go(ending.pr, ending.words, ending.method)
        return close_review(ending.pr, ending.followups, ending.method)
    args = parse_args(argv)
    if not args:
        print(__doc__)
        return 3
    pr, who, adversarial = args
    meta, attempt, results, tests, finished = None, None, {}, None, False

    def finish(status, code):
        nonlocal finished
        if attempt is not None:
            providers = {name: review.verdict or ('UNAVAILABLE' if review.unavailable else 'INCOMPLETE')
                         for name, review in results.items()}
            reasons = {name: review.unavailable for name, review in results.items() if review.unavailable}
            outcome = dict(attempt, status=status, providers=providers, reasons=reasons, tests=tests)
            post_run(pr, meta, outcome)
            finished = True
        return code

    try:
        meta = metadata(pr)
        unchanged(pr, meta)
        base_name, head = meta['baseRefName'], meta['headRefOid']
        if who == 'auto':
            if (common.config().get('pr_gate') or {}).get('allow_single_on_unavailable') is True:
                configured = common.review_test_command('/'.join(meta['url'].split('/')[3:5]))
                if configured is not None:
                    public_test_command(configured)
            attempt = {'run_id': uuid.uuid4().hex, 'head': head, 'base': base_name,
                       'base_oid': meta['baseRefOid'], 'status': 'RUNNING'}
            post_run(pr, meta, attempt)
        base = fetch_base(meta)
        if who == 'auto' and common.required_reviews() == 1:
            results = required_first(base, meta.get('headRefName'))
        elif who == 'auto':
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = {'Codex': pool.submit(codex_review, base, False),
                           'Claude': pool.submit(claude_review, base)}
                results = {name: future.result() for name, future in futures.items()}
        else:
            results = {who.capitalize(): codex_review(base, adversarial) if who == 'codex' else claude_review(base)}
        unchanged(pr, meta)
        # A failed GitHub request after a PASS must never hide a blocker already known to this process.
        for name, review in sorted(results.items(), key=lambda item: item[1].verdict != 'BLOCK'):
            if review.verdict:
                title = name + (' adversarial review' if adversarial else ' review')
                text, count = redact(review.text)
                print('pr_review: redacted %d secret-like string(s) from the review before posting' % count)
                post_comment(pr, meta, verdict_comment(title, head, text, review.verdict,
                                                     attempt['run_id'] if attempt else None))
            else:
                text, _ = redact(review.text)
                print('pr_review: %s %s; no verdict posted.\n%s' %
                      (name, 'unavailable (' + review.unavailable + ')' if review.unavailable else 'review incomplete', text))
        if any(r.verdict == 'BLOCK' for r in results.values()):
            return finish('BLOCK', 1)
        if who == 'auto' and persisted_blockers(pr, meta):
            print('pr_review: a blocking verdict on this head has not been superseded')
            return finish('BLOCK', 1)
        if all(r.verdict == 'PASS' for r in results.values()):
            return finish('PASS', 0)
        if who != 'auto':
            return finish('INCOMPLETE', 3)
        missing = [(name, r) for name, r in results.items() if r.unavailable]
        passed = [r for r in results.values() if r.verdict == 'PASS']
        gate = common.config().get('pr_gate') or {}
        if len(missing) != 1 or len(passed) != 1 or gate.get('allow_single_on_unavailable') is not True:
            print('pr_review: fallback needs one real PASS, one confirmed unavailable provider and enabled policy')
            return finish('INCOMPLETE', 3)
        slug = '/'.join(meta['url'].split('/')[3:5])
        command = common.review_test_command(slug)
        if command is None:
            raise ValueError('no full test command is configured for ' + slug)
        public_test_command(command)
        unchanged(pr, meta)
        tests = run_tests(command, slug, head)
        unchanged(pr, meta)
        name, review = missing[0]
        evidence = {'head': head, 'base': base_name, 'base_oid': meta['baseRefOid'],
                    'run_id': attempt['run_id'], 'provider': name, 'status': 'UNAVAILABLE',
                    'reason': review.unavailable, 'tests': tests}
        post_availability(pr, meta, evidence, review.text)
        if tests['status'] != 'PASS':
            print('pr_review: fallback held: the full tests failed or reported no positive test count')
            return finish('FAIL', 3)
        if persisted_blockers(pr, meta):
            print('pr_review: a blocking verdict on this head has not been superseded')
            return finish('BLOCK', 1)
        code = finish('PASS', 0)
        print('pr_review: fallback satisfied by one PASS and %d passing tests' % tests['count'])
        return code
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print('pr_review: ' + diagnostic(str(exc)))
        if attempt is not None and not finished:
            try:
                finish('BLOCK' if any(review.verdict == 'BLOCK' for review in results.values()) else 'INCOMPLETE', 3)
            except (OSError, ValueError, subprocess.SubprocessError) as posting:
                print('pr_review: attempt remains held: ' + diagnostic(str(posting)))
        return 3



if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
