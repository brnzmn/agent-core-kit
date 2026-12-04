"""Shared logic for agent-core-kit hooks and scripts (standard library only, Python 3.9+).

Paths: CORE is the kit (shared code), LOCAL holds everything personal (rulebook, config, learning loop data).
"""
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections import Counter

HOME = os.path.expanduser('~')
_HERE = os.path.dirname(os.path.abspath(__file__))


def _find_core():
    env = os.environ.get('AGENT_CORE_DIR')
    if env:
        return os.path.abspath(os.path.expanduser(env))
    try:
        with open(os.path.join(_HERE, '.core-dir'), encoding='utf-8') as fh:
            got = fh.read().strip()
        if got:
            return os.path.abspath(os.path.expanduser(got))
    except OSError:
        pass
    repo = os.path.dirname(os.path.dirname(_HERE))  # claude/hooks/common.py inside a kit checkout
    if os.path.isfile(os.path.join(repo, 'install.sh')) and os.path.isdir(os.path.join(repo, 'adapters')):
        return repo
    return os.path.join(HOME, 'agent-core-kit')


def _find_local():
    env = os.environ.get('AGENT_CORE_LOCAL')
    if env:
        return os.path.abspath(os.path.expanduser(env))
    try:
        with open(os.path.join(_HERE, '.local-dir'), encoding='utf-8') as fh:  # written by the installer
            got = fh.read().strip()
        if got:
            return os.path.abspath(os.path.expanduser(got))
    except OSError:
        pass
    return os.path.join(CORE, 'local')


CORE = _find_core()
LOCAL = _find_local()
LEARN = os.path.join(LOCAL, 'learning')
INBOX = os.path.join(LEARN, 'inbox')
STATE_FILE = os.path.join(LEARN, '.state.json')
ERRLOG = os.path.join(LEARN, 'hook-errors.log')
CONFIG_PATH = os.path.join(LOCAL, 'config.json')
RULEBOOK = os.path.join(LOCAL, 'AGENTS.md')
GENERATED = (os.path.join(HOME, '.claude', 'CLAUDE.md'), os.path.join(HOME, '.codex', 'AGENTS.md'))
ICLOUD_ROOTS = tuple(os.path.join(HOME, d) for d in ('Documents', 'Desktop', os.path.join('Library', 'Mobile Documents')))
BUDGETS = {'core': 120, 'adapter': 60, 'agents': 150, 'claude_adapter': 40, 'claude_full': 150, 'rule': 80}
DEFAULTS = {
    'user_name': '',
    'projects_root': '',
    'protected_dirs': [],
    'protected_supabase': {},
    'gated_models': ['fable'],
    'stop_hook': True,
    'question_hook': True,
    'sync_on_start': False,
    'icloud_warning': True,
    'spend_limit_usd': 5,
    'permission_mode': '',
    'auto_mode_environment': [],
    'pr_gate': {'enabled': True, 'branches': ['main', 'master', 'production'], 'repos': '*', 'reviewers': [],
                'trust_codex_bot': False, 'allow_single_on_unavailable': False, 'test_commands': {},
                'required_reviews': 2},
    'advice': {'gemini_fallback': False},
    'routing': {'claude_week_limit_pct': 80},
    'codex': {'models': {}, 'pin_memories_off': False},
}
_CONFIG = None


def tilde(path):
    """path with the home folder written as ~, for messages and commands shown to people."""
    p = os.path.abspath(os.path.expanduser(path))
    return '~' + p[len(HOME):] if p == HOME or p.startswith(HOME + os.sep) else p


def kit_cmd(rel, interpreter=None):
    """A shell command whose absolute kit script path is always one literal argument."""
    path = shlex.quote(os.path.abspath(os.path.expanduser(os.path.join(CORE, rel))))
    if interpreter is None:
        interpreter = 'python3' if rel.endswith('.py') else ('bash' if rel.endswith('.sh') else '')
    return (interpreter + ' ' + path).strip()


def config(reload=False):
    """DEFAULTS merged with LOCAL/config.json (one level deep for dict values). Never raises."""
    global _CONFIG
    if _CONFIG is not None and not reload:
        return _CONFIG
    out = json.loads(json.dumps(DEFAULTS))
    try:
        with open(CONFIG_PATH, encoding='utf-8') as fh:
            mine = json.load(fh)
    except (OSError, ValueError):
        mine = {}
    for key, value in (mine.items() if isinstance(mine, dict) else []):
        if key.startswith('_'):
            continue
        if key == 'protected_dirs' and isinstance(value, list):
            # A malformed sibling must not erase paths the user explicitly protected.
            value = [entry for entry in value if isinstance(entry, str) and entry.strip()]
        if key in DEFAULTS and not _fits(key, value):
            continue  # a malformed setting keeps its default instead of crashing or switching off a guard
        if key == 'pr_gate':
            value = {k: v for k, v in value.items()
                     if k not in DEFAULTS[key] or (k == 'repos' and isinstance(v, (str, list)))
                     or _fits_default(DEFAULTS[key][k], v)}
        if isinstance(out.get(key), dict) and isinstance(value, dict):
            out[key] = dict(out[key], **value)
        else:
            out[key] = value
    _CONFIG = out
    return out


def _fits(key, value):
    """Known config keys keep their default on a type error; list-valued guard settings also accept one string."""
    if key == 'protected_supabase':
        return isinstance(value, dict) or _fits_default([], value)
    return _fits_default(DEFAULTS[key], value)


def _fits_default(default, value):
    """Only a boolean false disables a policy switch; malformed nested values retain safe defaults."""
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, (int, float)):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if isinstance(default, list):
        return (isinstance(value, str) and bool(value.strip()) or isinstance(value, list)
                and all(isinstance(member, str) and bool(member.strip()) for member in value))
    return isinstance(value, type(default))


def user():
    return str(config().get('user_name') or '').strip() or 'the user'


def required_reviews():
    """1 only when pr_gate.required_reviews is the integer 1, else 2. A wrongly typed value was already dropped by
    config(); the type check here also keeps 1.0 (and a boolean, which is an int) from selecting the looser policy."""
    value = (config().get('pr_gate') or {}).get('required_reviews')
    return 1 if type(value) is int and value == 1 else 2


def required_reviewer(head_ref):
    """The vendor that did not write the PR, told from the head branch name: codex/ is Codex's work, so Claude reviews
    it; anything else, including a missing name, gets Codex. The branch name is a convention, not a proof of who wrote
    the diff."""
    return 'Claude' if isinstance(head_ref, str) and head_ref.startswith('codex/') else 'Codex'


def review_test_command(slug):
    """Configured full-suite argv for a repo. Missing or malformed configuration cannot supply test evidence."""
    gate = config().get('pr_gate') or {}
    commands = gate.get('test_commands')
    normalized = {key.lower(): value for key, value in commands.items() if isinstance(key, str)} if isinstance(commands, dict) else {}
    command = normalized.get(slug.lower())
    if isinstance(command, list) and command and all(isinstance(a, str) and a.strip() and '\x00' not in a for a in command):
        return command[:]
    return None


def protected_re():
    """Regex matching a configured protected folder as a whole path component; never matches when none are set."""
    names = []
    for d in config().get('protected_dirs') or []:
        d = str(d).strip().rstrip('/')
        if d:
            names.append(re.escape(os.path.basename(os.path.expanduser(d))))
    if not names:
        return re.compile(r'(?!x)x')
    return re.compile(r'(^|[/=:])(' + '|'.join(sorted(set(names))) + r')(/|$)')


HEADER = ('<!-- Generated by {kit}/bin/build.py from kit defaults, local/AGENTS.md and adapters/{a}.md. Personal changes belong in '
          'local/AGENTS.md (through /learn) or local/{a}.md, followed by: bash {kit}/install.sh --sync -->\n\n')


def render(text):
    """Fill the kit placeholders in shipped markdown: {{KIT}} is the kit folder (with ~), {{USER}} the user's name."""
    name = user()
    if name == 'the user':  # no name set: "The user" where the placeholder starts a sentence or a line
        text = re.sub(r'(^\s*(?:[-*|#]\s*)*|[.!?:]\s+)\{\{USER\}\}', lambda m: m.group(1) + 'The user', text, flags=re.M)
    return text.replace('{{KIT}}', tilde(CORE)).replace('{{USER}}', name)


def log_error(where, exc):
    try:
        os.makedirs(LEARN, exist_ok=True)
        with open(ERRLOG, 'a', encoding='utf-8') as fh:
            fh.write('%s %s %r\n' % (time.strftime('%Y-%m-%dT%H:%M:%S'), where, exc))
    except Exception:
        pass


def read(path):
    with open(path, encoding='utf-8', errors='replace') as fh:
        return fh.read()


def count_lines(text):
    return text.count('\n') + (1 if text and not text.endswith('\n') else 0)


def build_text(adapter):
    """The generated global instructions for a tool. Raises OSError when the rulebook is missing (run install.sh)."""
    default = read(os.path.join(CORE, 'templates', 'core', 'github-prs.md')).rstrip('\n') + '\n\n'
    core = read(RULEBOOK).rstrip('\n') + '\n'
    ad = read(os.path.join(CORE, 'adapters', adapter + '.md'))
    mine = os.path.join(LOCAL, adapter + '.md')
    extra = ('\n' + read(mine).strip('\n') + '\n') if os.path.isfile(mine) else ''
    return render(HEADER.format(a=adapter, kit=tilde(CORE)) + default + core + ad.rstrip('\n') + '\n' + extra)


def instruction_kind(path, text=None):
    """Return (kind, line budget) for an instruction file, or (None, None)."""
    p = os.path.abspath(path)
    base = os.path.basename(p)
    if p == os.path.abspath(RULEBOOK):
        return 'core', BUDGETS['core']
    if (p.startswith(os.path.join(os.path.abspath(CORE), 'adapters') + os.sep) and p.endswith('.md')) or \
            p in (os.path.join(LOCAL, 'claude.md'), os.path.join(LOCAL, 'codex.md')):
        return 'adapter', BUDGETS['adapter']
    if (os.sep + os.path.join('.claude', 'rules') + os.sep) in p and p.endswith('.md'):
        return 'rule', BUDGETS['rule']
    if base in ('AGENTS.md', 'GEMINI.md'):
        return 'agents', BUDGETS['agents']
    if base in ('CLAUDE.md', 'CLAUDE.local.md'):
        if text is not None and re.search(r'^\s*@\S*AGENTS\.md\s*$', text, re.M):
            return 'claude_adapter', BUDGETS['claude_adapter']
        return 'claude_full', BUDGETS['claude_full']
    return None, None


_LOG_ALWAYS = (r"(build status|project status|current status|status updates?|progress log|changelog|change log|"
               r"session log|session notes|work log|build log|dev log|done so far|recent changes|recent work|"
               r"what'?s done|what'?s new|latest updates?)")
_LOG_BARE = r"(status|progress|done|completed|in progress)"
LOG_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*(" + _LOG_ALWAYS + r"\b.*|" + _LOG_BARE +
                         r"\s*(\(.*\)|\d{4}-\d\d(-\d\d)?.*)?)\s*$", re.I)
DATED_ENTRY = re.compile(r"^\s*([-*+]\s+|\d+[.)]\s+)?(\*\*|__)?[\[(]?20\d\d-\d\d-\d\d\b.*\b(added|fixed|shipped|merged|"
                         r"landed|implemented|completed|done|wired|migrated|deployed|released|refactored|rewrote|removed|"
                         r"now (sets|uses|has|runs|supports))\b", re.I)
STATUS_MARK = re.compile(r"(✅|☑|✔|\bDONE\b|\bWIP\b|\bNOT (YET )?(MERGED|DONE|PROVISIONED|SHIPPED)\b|\bIN PROGRESS\b)")


def log_signals(lines):
    """Split lines into (log headings, dated progress entries, status marks), ignoring code fences."""
    heads, dated, marks = [], [], []
    in_code = False
    for line in lines:
        if line.strip().startswith('```'):
            in_code = not in_code
            continue
        if in_code:
            continue
        if LOG_HEADING.match(line):
            heads.append(line)
        elif DATED_ENTRY.search(line):
            dated.append(line)
        elif STATUS_MARK.search(line):
            marks.append(line)
    return heads, dated, marks


def log_entry(lines):
    """The first log-shaped line among added lines (a log heading, 2+ dated entries, or 3+ dated/status lines)."""
    heads, dated, marks = log_signals(lines)
    if heads or len(dated) >= 2 or len(dated) + len(marks) >= 3:
        return (heads + dated + marks)[0].strip()[:120]
    return None


def added_lines(old, new):
    pool = Counter(old.splitlines())
    out = []
    for line in new.splitlines():
        if pool.get(line, 0) > 0:
            pool[line] -= 1
        else:
            out.append(line)
    return out


START_CORRECTION = re.compile(
    r"^\W*(no(?!\s+(problem|worries|need|rush|thanks|idea|doubt))\b|nope\b|wrong\b|stop (it|that|doing)\b|"
    r"not (that|this|what)\b|that'?s not\b|thats not\b|i said\b|i told you\b|i asked\b|why (did|are|would) you\b|"
    r"revert\b|undo\b|hay\u0131r\b|yanl\u0131\u015f\b|dur\b|no hagas\b)", re.I)
ANY_CORRECTION = re.compile(
    r"\b(wrong|incorrect|not what i (asked|wanted|said)|that'?s not (it|right|what)|you (forgot|missed|ignored|broke|"
    r"deleted|skipped)|i (already )?(said|told you|asked)|again\?|still (broken|wrong|failing)|didn'?t (i|you)|"
    r"why did you|stop doing|you keep)\b", re.I)
FRUSTRATION = re.compile(r"\b(fuck\w*|shit\w*|wtf|ffs|bullshit|damn it|goddamn)\b", re.I)
STRONG_STANDING = re.compile(r"\b(from now on|going forward|remember (this|that)|don'?t ever|never again|for future reference|note for next time)\b", re.I)
STANDING = re.compile(r"\b(always|never|every time)\b", re.I)


def score_prompt(text):
    """Heuristic score for 'this prompt corrects the agent'. 2 or more gets logged."""
    t = (text or '').strip()
    if not t or t.startswith('/') or t.startswith('<'):
        return 0, []
    score, sig = 0, []
    if START_CORRECTION.search(t[:80]):
        score += 2
        sig.append('starts-with-correction')
    hits = set(m.group(0).lower() for m in ANY_CORRECTION.finditer(t))
    if hits:
        score += min(len(hits), 2)
        sig.append('correction x%d' % len(hits))
    if FRUSTRATION.search(t):
        score += 2
        sig.append('frustration')
    if STRONG_STANDING.search(t):
        score += 2
        sig.append('standing-instruction')
    elif STANDING.search(t):
        score += 1
        sig.append('always-never')
    if len(re.findall(r'\b[A-Z]{4,}\b', t)) >= 3 or '!!' in t:
        score += 1
        sig.append('emphasis')
    return score, sig


def make_id(rec):
    key = '%s|%s' % (rec.get('session', ''), (rec.get('text') or '')[:300])
    return hashlib.sha1(key.encode('utf-8', 'ignore')).hexdigest()[:12]


def append_inbox(rec):
    os.makedirs(INBOX, exist_ok=True)
    rec.setdefault('ts', time.strftime('%Y-%m-%dT%H:%M:%S'))
    rec.setdefault('id', make_id(rec))
    with open(os.path.join(INBOX, time.strftime('%Y-%m') + '.jsonl'), 'a', encoding='utf-8') as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + '\n')
    return rec['id']


def inbox_records():
    out = []
    if not os.path.isdir(INBOX):
        return out
    for fn in sorted(os.listdir(INBOX)):
        if not fn.endswith('.jsonl'):
            continue
        try:
            with open(os.path.join(INBOX, fn), encoding='utf-8', errors='replace') as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        try:
                            out.append(json.loads(line))
                        except ValueError:
                            pass
        except OSError:
            pass
    return out


def load_state():
    try:
        with open(STATE_FILE, encoding='utf-8') as fh:
            return json.load(fh)
    except Exception:
        return {}


def save_state(state):
    os.makedirs(LEARN, exist_ok=True)
    tmp = STATE_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(state, fh, indent=1)
    os.replace(tmp, STATE_FILE)


def learning_backlog():
    """(number of unreviewed inbox records, timestamp of the last review or None)."""
    st = load_state()
    done = set(st.get('processed_ids') or [])
    ids = set(r.get('id') for r in inbox_records() if r.get('id') and r.get('id') not in done)
    return len(ids), st.get('last_review_ts')


def repo_root(start):
    if not start:
        return None
    p = os.path.abspath(os.path.expanduser(start))
    while True:
        if os.path.exists(os.path.join(p, '.git')):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            return None
        p = parent


def in_icloud(path):
    if sys.platform != 'darwin' or not config().get('icloud_warning', True):
        return False
    p = os.path.abspath(path)
    return any(p == r or p.startswith(r + os.sep) for r in ICLOUD_ROOTS)


# Codex user turns the user did not type: automation heartbeats, delegations from another agent, question replies
CODEX_NOT_TYPED = re.compile(r'^\s*<(heartbeat|codex_delegation|send_user_message_question_reply)\b')
CODEX_BROWSER = re.compile(r'(?s)^\s*<in-app-browser-context\b.*?</in-app-browser-context>\s*')
CODEX_REQUEST = '## My request for Codex:'
CODEX_AGENT_CLIENTS = ('Claude Code',)  # app-server clients that send another agent's prompts (codex-plugin-cc)


def codex_meta(path):
    """session_meta of a rollout (its first line), or None when it cannot be read."""
    try:
        if path.endswith('.zst'):
            with subprocess.Popen(['zstd', '-dcq', path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
                first = proc.stdout.readline()
                proc.kill()
        else:
            with open(path, 'rb') as fh:
                first = fh.readline()
        ev = json.loads(first)
    except (OSError, ValueError):
        return None
    return ev.get('payload') if ev.get('type') == 'session_meta' else None


def codex_typed(meta):
    """Only sessions the user drove: not subagent or guardian threads (their user turns come from the parent agent),
    not codex exec or MCP runs (scripted prompts), not the Claude plugin's app-server threads."""
    src = meta.get('source')
    return not (meta.get('parent_thread_id') or isinstance(src, dict) or src in ('exec', 'mcp')
                or meta.get('thread_source') not in (None, 'user') or meta.get('originator') in CODEX_AGENT_CLIENTS)


def codex_user_text(text):
    if CODEX_NOT_TYPED.match(text):
        return ''
    text = CODEX_BROWSER.sub('', text)
    if CODEX_REQUEST in text:
        text = text.split(CODEX_REQUEST, 1)[1]
    return text.strip()
