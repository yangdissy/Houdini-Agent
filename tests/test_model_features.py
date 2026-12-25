# -*- coding: utf-8 -*-
"""Model feature declarations used by the image-input guard."""

import ast
import unittest
from pathlib import Path

from houdini_agent.utils.model_catalog import PROVIDER_SOURCES


def _model_features():
    source_path = Path(__file__).parents[1] / 'houdini_agent' / 'ui' / 'header.py'
    tree = ast.parse(source_path.read_text(encoding='utf-8-sig'))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            if any(isinstance(target, ast.Attribute) and target.attr == '_model_features'
                   for target in node.targets):
                return ast.literal_eval(node.value)
    raise AssertionError('_model_features declaration not found')


class ModelFeaturesTest(unittest.TestCase):
    def test_of3d_gpt_56_supports_image_input(self):
        self.assertTrue(_model_features()['gpt-5.6']['supports_vision'])

    def test_of3d_chat_models_have_image_input_configuration(self):
        features = _model_features()
        for model in PROVIDER_SOURCES['of3d'].static_models:
            with self.subTest(model=model):
                self.assertEqual(features[model], {
                    'supports_prompt_caching': False,
                    'supports_vision': True,
                })

    def test_siliconflow_deepseek_v41_flash_supports_image_input(self):
        self.assertTrue(
            _model_features()['deepseek-ai/DeepSeek-V4.1-Flash']['supports_vision']
        )

    def test_deepseek_flash_supports_image_input_and_prompt_caching(self):
        self.assertEqual(_model_features()['deepseek-flash'], {
            'supports_prompt_caching': True,
            'supports_vision': True,
        })

    def test_kimi_k3_models_support_image_input_and_prompt_caching(self):
        features = _model_features()
        for model in ('k3.2-flash', 'k3.1-pro', 'k3.1-pro-highspeed'):
            with self.subTest(model=model):
                self.assertEqual(features[model], {
                    'supports_prompt_caching': True,
                    'supports_vision': True,
                })


if __name__ == '__main__':
    unittest.main()