#!/usr/bin/env python3
"""Route covered GitHub connector merges through the kit's shell gate."""
import json
import os
import re
import subprocess
import sys

from guard import gate_branches, gate_covers

CODEX_GITHUB = 'mcp__codex_apps__github_merge_pull_request'
CODEX_ENABLE_AUTO_MERGE = 'mcp__codex_apps__github_enable_auto_merge'
OFFICIAL_GITHUB = (
    'mcp__github__merge_pull_request',
    'mcp__github-mcp-server__merge_pull_request',
    'mcp__plugin_github_github__merge_pull_request',
)
IMMEDIATE_TOOLS = (CODEX_GITHUB, *OFFICIAL_GITHUB)
TOOLS = (*IMMEDIATE_TOOLS, CODEX_ENABLE_AUTO_MERGE)
MATCHER = '^(?:' + '|'.join(IMMEDIATE_TOOLS) + ')$'
AUTO_MATCHER = '^' + CODEX_ENABLE_AUTO_MERGE + '$'
SLUG = r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}'
PR_URL = re.compile(r'https://github\.com/(' + SLUG + r')/pull/([1-9][0-9]*)', re.I)
HEAD_SHA = re.compile(r'[0-9a-f]{40}', re.I)
GH_TIMEOUT = 4


def merge_target(tool, args):
    if not isinstance(args, dict):
        raise ValueError('missing tool input')
    if tool in (CODEX_GITHUB, CODEX_ENABLE_AUTO_MERGE):
        slug = args.get('repository_full_name')
        number = args.get('pr_number')
        expected = args.get('expected_head_sha')
    else:
        owner, repo = args.get('owner'), args.get('repo')
        if not isinstance(owner, str) or not isinstance(repo, str) or '/' in owner or '/' in repo:
            raise ValueError('invalid owner or repo')
        slug = owner + '/' + repo
        number = args.get('pullNumber')
        expected = args.get('expectedHeadSha')
    if (not isinstance(slug, str) or not re.fullmatch(SLUG, slug) or slug.rsplit('/', 1)[1] in ('.', '..')
            or type(number) is not int or not 1 <= number <= 2_147_483_647):
        raise ValueError('invalid repo or pull request number')
    if expected is not None and (not isinstance(expected, str) or not HEAD_SHA.fullmatch(expected)):
        raise ValueError('invalid expected head SHA')
    return slug, number, expected


def deny_reason(event):
    tool = event.get('tool_name')
    if not isinstance(tool, str):
        return 'GitHub merge tool name is missing.'
    if tool not in TOOLS:
        return ''
    branches = gate_branches()
    if not branches:
        return ''
    try:
        slug, number, expected = merge_target(tool, event.get('tool_input'))
    except ValueError:
        return 'GitHub merge target is incomplete or invalid.'
    # Repo coverage is the same for every configured branch.
    if not gate_covers(slug, branches[0]):
        return ''
    if tool == CODEX_ENABLE_AUTO_MERGE:
        # Scheduling cannot pin the target branch or commit that GitHub eventually merges.
        return ('Auto-merge is blocked for %s PR %d. Inspect the target, head and required checks, '
                'then use the shell gate with an immediate gh pr merge.' % (slug, number))
    gh = os.environ.get('AGENT_CORE_GH') or 'gh'
    try:
        out = subprocess.run([gh, 'pr', 'view', str(number), '--repo', 'github.com/' + slug,
                              '--json', 'url,baseRefName,headRefOid'], capture_output=True, check=True,
                             text=True, stdin=subprocess.DEVNULL, timeout=GH_TIMEOUT)
        pr = json.loads(out.stdout)
        url = PR_URL.fullmatch(pr['url'])
        branch, head = pr['baseRefName'], pr['headRefOid']
        if (not url or url[1].lower() != slug.lower() or int(url[2]) != number or
                not isinstance(branch, str) or not branch or any(c.isspace() for c in branch)
                or not HEAD_SHA.fullmatch(head)):
            raise ValueError('invalid GitHub PR')
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return 'Could not verify the GitHub merge target. Inspect the pull request before using the shell gate.'
    if not gate_covers(slug, branch):
        return ''
    if expected and expected.lower() != head.lower():
        return 'The GitHub pull request head moved. Review the current head before merging it.'
    method = event['tool_input'].get('merge_method')
    flag = ' --' + method if method in ('merge', 'squash', 'rebase') else ''
    return ('Use the shell merge gate after verifying the target and confirming the required review and CI checks '
            'for this head. Run gh pr merge %d --repo github.com/%s --match-head-commit %s%s'
            % (number, slug, head, flag))


def main():
    try:
        reason = deny_reason(json.load(sys.stdin))
    except Exception:
        reason = 'Could not verify GitHub merge policy.'
    if reason:
        print('agent-core: ' + reason, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
