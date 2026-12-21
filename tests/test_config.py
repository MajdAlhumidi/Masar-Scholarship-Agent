"""Validate provider selection without loading any local .env file or using a network."""
import os
import unittest
from unittest.mock import patch

from config import ENV_KEYS, get_llm_config, llm_configured


class LLMConfigTests(unittest.TestCase):
    @patch.dict(os.environ, {'OPENAI_API_KEY': 'synthetic-openai-key'}, clear=True)
    def test_default_provider_is_openai(self):
        self.assertEqual(get_llm_config(), {
            'model': 'gpt-4o-mini', 'api_key': 'synthetic-openai-key'
        })
        self.assertTrue(llm_configured())

    @patch.dict(os.environ, {'LLM_PROVIDER': 'openai', 'OPENAI_MODEL': 'custom-openai-model',
                             'OPENAI_API_KEY': 'synthetic-openai-key', 'ZAI_API_KEY': 'synthetic-zai-key',
                             'ZAI_MODEL': 'glm-5.3-flash', 'ZAI_BASE_URL': 'https://api.z.ai/api/paas/v4'}, clear=True)
    def test_openai_config_does_not_use_zai_settings(self):
        self.assertEqual(get_llm_config(), {
            'model': 'custom-openai-model', 'api_key': 'synthetic-openai-key'
        })

    @patch.dict(os.environ, {'LLM_PROVIDER': 'zai', 'ZAI_MODEL': 'glm-5.3-flash',
                             'ZAI_API_KEY': 'synthetic-zai-key', 'ZAI_BASE_URL': 'https://api.z.ai/api/coding/paas/v4',
                             'OPENAI_API_KEY': 'synthetic-openai-key', 'OPENAI_MODEL': 'unused-openai-model'}, clear=True)
    def test_zai_uses_only_its_own_model_key_and_endpoint(self):
        self.assertEqual(get_llm_config(), {
            'model': 'glm-5.3-flash', 'api_key': 'synthetic-zai-key',
            'base_url': 'https://api.z.ai/api/coding/paas/v4',
        })
        self.assertTrue(llm_configured())

    @patch.dict(os.environ, {'LLM_PROVIDER': 'zai', 'ZAI_MODEL': 'glm-5.3-flash',
                             'ZAI_API_KEY': 'synthetic-zai-key'}, clear=True)
    def test_zai_default_endpoint(self):
        self.assertEqual(get_llm_config()['base_url'], 'https://api.z.ai/api/paas/v4')
        self.assertTrue(llm_configured())

    @patch.dict(os.environ, {'LLM_PROVIDER': 'zai', 'ZAI_MODEL': 'glm-5.3-flash',
                             'OPENAI_API_KEY': 'synthetic-openai-key'}, clear=True)
    def test_missing_zai_key_never_borrows_openai_key(self):
        self.assertFalse(get_llm_config()['api_key'])
        self.assertFalse(llm_configured())

    @patch.dict(os.environ, {'LLM_PROVIDER': 'openai', 'ZAI_MODEL': 'glm-5.3-flash',
                             'ZAI_API_KEY': 'synthetic-zai-key'}, clear=True)
    def test_missing_openai_key_never_borrows_zai_key(self):
        self.assertFalse(get_llm_config()['api_key'])
        self.assertFalse(llm_configured())

    @patch.dict(os.environ, {'LLM_PROVIDER': 'zai', 'ZAI_API_KEY': 'synthetic-zai-key'}, clear=True)
    def test_zai_requires_model_id(self):
        self.assertFalse(llm_configured())

    @patch.dict(os.environ, {'LLM_PROVIDER': 'unknown', 'OPENAI_API_KEY': 'synthetic-openai-key',
                             'ZAI_MODEL': 'glm-5.3-flash', 'ZAI_API_KEY': 'synthetic-zai-key'}, clear=True)
    def test_unknown_provider_is_not_configured(self):
        self.assertFalse(llm_configured())

    def test_provider_settings_are_allowlisted(self):
        self.assertTrue({'LLM_PROVIDER', 'ZAI_MODEL', 'ZAI_API_KEY', 'ZAI_BASE_URL'} <= ENV_KEYS)


if __name__ == '__main__':
    unittest.main()
