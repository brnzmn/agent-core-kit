"""Exercise the Gemini advice CLI with stubbed TLS and Keychain boundaries."""
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from helpers import BIN

spec = importlib.util.spec_from_file_location('second_gemini', os.path.join(BIN, 'second.py'))
second = importlib.util.module_from_spec(spec)
spec.loader.exec_module(second)


class GeminiAdvice(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {}, clear=True).start()
        self.tls = patch.object(second.http.client, 'HTTPSConnection').start()
        self.request = self.tls.return_value.request
        self.response = self.tls.return_value.getresponse.return_value.__enter__.return_value
        self.secret = patch.object(second, 'bounded').start()
        self.secret.return_value = subprocess.CompletedProcess([], 2, '', 'not in keychain')
        self.response.status = 200
        self.config = patch.object(second.usage.common, 'config', return_value={'advice': {'gemini_fallback': True}}).start()

    def run_advice(self, *args, provider='gemini'):
        stdout, stderr = io.StringIO(), io.StringIO()
        flags = ['--from', 'codex'] + (['--to', provider] if provider else [])
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = second.main([*flags, *args])
        return code, stdout.getvalue() + stderr.getvalue()

    def reply(self, body):
        self.response.read.return_value = json.dumps(body).encode()

    def test_direct_uses_google_only_and_sends_only_redacted_material(self):
        os.environ.update(GOOGLE_API_KEY='sample-google-secret', OPENROUTER_API_KEY='sample-router-secret')
        self.reply({
            'candidates': [{'finishReason': 'STOP', 'content': {'parts': [
                {'text': 'hidden trace', 'thought': True},
                {'text': 'low: sample-google-secret\n**VERDICT:** BLOCK\n'}]}}],
            'usageMetadata': {'promptTokenCount': 120, 'candidatesTokenCount': 18, 'thoughtsTokenCount': 2},
        })
        code, output = self.run_advice('Is token = sk-sample1234567890abcdefgh leaked?')
        self.assertEqual(code, 0)
        self.assertIn('Gemini gemini-3.1-flash-lite via Google answered', output)
        self.assertIn('120 input tokens, 18 output tokens, 2 thinking tokens', output)
        self.assertNotIn('sample-google-secret', output)
        self.assertNotIn('hidden trace', output)
        self.assertNotIn('VERDICT', output)
        self.secret.assert_not_called()
        self.tls.assert_called_once_with('generativelanguage.googleapis.com', timeout=second.GEMINI_TIMEOUT)
        method, path, body, headers = self.request.call_args.args
        self.assertEqual((method, path), ('POST', '/v1beta/models/gemini-3.1-flash-lite:generateContent'))
        self.assertEqual(headers['x-goog-api-key'], 'sample-google-secret')
        data = json.loads(body)
        self.assertNotIn('tools', data)
        self.assertEqual(data['generationConfig']['maxOutputTokens'], second.GEMINI_OUTPUT_TOKENS)
        self.assertEqual(data['generationConfig']['thinkingConfig'], {'thinkingLevel': 'MINIMAL'})
        self.assertEqual(data['contents'][0]['parts'][0]['text'], 'Is token = [REDACTED] leaked?')

    def test_openrouter_uses_keychain_once_and_reports_usage(self):
        self.secret.side_effect = [
            subprocess.CompletedProcess([], 2, '', ''),
            subprocess.CompletedProcess([], 0, 'sample-router-secret\n', ''),
        ]
        self.reply({'choices': [{'finish_reason': 'stop', 'message': {'content': 'sample advice'}}],
                    'usage': {'prompt_tokens': 123, 'completion_tokens': 45, 'cost': 0.0000025}})
        with tempfile.TemporaryDirectory() as working_dir:
            plan = Path(working_dir) / 'plan.md'
            plan.write_text('# Plan\nRoll back if verification fails.\n', encoding='utf-8')
            code, output = self.run_advice('--plan', str(plan))
        self.assertEqual(code, 0)
        self.assertIn('sample advice', output)
        self.assertIn('Gemini gemini-2.5-flash-lite via OpenRouter', output)
        self.assertIn('123 input tokens, 45 output tokens, OpenRouter reported $0.000002500', output)
        self.assertEqual([call.args[0][-2:] for call in self.secret.call_args_list],
                         [['get', 'google/gemini'], ['get', 'openrouter/gemini']])
        self.tls.assert_called_once_with('openrouter.ai', timeout=second.GEMINI_TIMEOUT)
        method, path, body, headers = self.request.call_args.args
        self.assertEqual((method, path), ('POST', '/api/v1/chat/completions'))
        self.assertEqual(headers['Authorization'], 'Bearer sample-router-secret')
        data = json.loads(body)
        self.assertEqual(data['model'], 'google/gemini-2.5-flash-lite')
        self.assertEqual(data['messages'][1]['content'], '# Plan\nRoll back if verification fails.\n')
        self.assertNotIn(str(plan), body.decode())
        self.assertEqual(data['max_tokens'], second.GEMINI_OUTPUT_TOKENS)
        self.assertEqual(data['provider']['max_price'], {'prompt': 0.10, 'completion': 0.40, 'request': 0})
        self.assertFalse(data['provider']['allow_fallbacks'])
        self.assertEqual(data['provider']['data_collection'], 'deny')
        self.assertNotIn('tools', data)

    def test_missing_keys_and_oversized_input_skip_transport(self):
        code, output = self.run_advice('hello')
        self.assertEqual(code, 3)
        self.assertIn('Gemini unavailable', output)
        self.assertEqual(self.run_advice('漢' * 43_000)[0], 2)
        self.tls.assert_not_called()

    def test_selected_transport_still_redacts_standalone_keys_from_other_accounts(self):
        os.environ['OPENROUTER_API_KEY'] = 'selected-router-key'
        self.reply({'choices': [{'finish_reason': 'stop', 'message': {'content': 'sample advice'}}]})
        google_key = 'AIza' + 'a' * 35
        router_key = 'sk-or-v1-' + 'b' * 64
        code, output = self.run_advice('Look at %s and %s.' % (google_key, router_key))
        self.assertEqual(code, 0)
        self.assertIn('redacted 2 from input', output)
        payload = json.loads(self.request.call_args.args[2])
        self.assertEqual(payload['messages'][1]['content'], 'Look at [REDACTED] and [REDACTED].')

    def test_implicit_asks_gemini_when_claude_is_unavailable_and_gemini_is_configured(self):
        os.environ['OPENROUTER_API_KEY'] = 'selected-router-key'
        self.reply({'choices': [{'finish_reason': 'stop', 'message': {'content': 'sample advice'}}]})
        with patch.object(second.usage, 'claude_auth', return_value=(False, 'authentication required')) as probe, \
                patch.object(second, 'ask_claude') as claude:
            code, output = self.run_advice('review my plan', provider=None)
        self.assertEqual(code, 0)
        self.assertIn('via OpenRouter', output)
        probe.assert_called_once()
        claude.assert_not_called()
        self.request.assert_called_once()

    def test_implicit_uses_claude_when_healthy_unknown_or_gemini_has_no_key(self):
        for available in (True, None, False):
            env = {'OPENROUTER_API_KEY': 'selected-router-key'} if available is not False else {}
            with self.subTest(available=available), \
                    patch.dict(os.environ, env, clear=True), \
                    patch.object(second.usage, 'claude_auth', return_value=(available, None)) as probe, \
                    patch.object(second, 'ask_claude', return_value=('sample advice', 'Claude answered')) as claude:
                code, output = self.run_advice('q', provider=None)
                self.assertEqual(code, 0)
                self.assertIn('Claude answered', output)
                probe.assert_called_once()
                claude.assert_called_once()
        self.request.assert_not_called()

    def test_fallback_is_opt_in_even_with_a_gemini_key(self):
        os.environ['OPENROUTER_API_KEY'] = 'selected-router-key'
        self.config.return_value = {'advice': {'gemini_fallback': False}}
        with patch.object(second.usage, 'claude_auth') as probe, \
                patch.object(second, 'ask_claude', return_value=('sample advice', 'Claude answered')):
            self.assertEqual(self.run_advice('q', provider=None)[0], 0)
        probe.assert_not_called()
        self.request.assert_not_called()

    def test_explicit_claude_stays_selected_without_probe_or_post_request_fallback(self):
        os.environ['OPENROUTER_API_KEY'] = 'selected-router-key'
        with patch.object(second.usage, 'claude_auth') as probe, \
                patch.object(second, 'ask_claude', return_value=(None, 'Claude unavailable: auth')) as claude:
            code, output = self.run_advice('q', provider='claude')
        self.assertEqual(code, 3)
        self.assertIn('Claude unavailable: auth', output)
        probe.assert_not_called()
        claude.assert_called_once()
        self.request.assert_not_called()

    def test_redirect_never_forwards_a_key_or_falls_back_to_router(self):
        os.environ.update(GEMINI_API_KEY='sample-google-secret', OPENROUTER_API_KEY='sample-router-secret')
        self.response.status = 307
        code, output = self.run_advice('hello')
        self.assertEqual(code, 3)
        self.assertIn('HTTP 307', output)
        self.assertNotIn('sample-google-secret', output)
        self.response.read.assert_not_called()
        self.secret.assert_not_called()
        self.request.assert_called_once()

    def test_rejected_or_truncated_generation_cannot_look_like_completed_advice(self):
        os.environ['OPENROUTER_API_KEY'] = 'sample-router-secret'
        for reply, message in (
            ({'choices': [{'finish_reason': 'length', 'message': {'content': 'truncated text'}}]}, 'output limit'),
            ({'choices': [{'finish_reason': 'content_filter', 'message': {'content': 'truncated text'}}]},
             'did not complete'),
            ({'choices': [None]}, 'malformed'),
        ):
            with self.subTest(message=message):
                self.request.reset_mock()
                self.reply(reply)
                code, output = self.run_advice('hello')
                self.assertEqual(code, 3)
                self.assertIn(message, output)
                self.assertNotIn('truncated text', output)
                self.request.assert_called_once()


if __name__ == '__main__':
    unittest.main()
