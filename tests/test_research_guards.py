"""Guards that prevent invalid data access and misleading backtest delivery."""

import unittest

from pydantic import ValidationError

from app.agent import validate_research_code
from app.flow import Flow
from app.research_contract import DataManifest


FLOW = Flow(title="均线回测", summary="上穿买入，下穿卖出",
            nodes=[{"id": "a", "label": "日线"}, {"id": "b", "label": "交易信号"}],
            edges=[{"source": "a", "target": "b"}])


class ResearchGuardsTest(unittest.TestCase):
    def test_backtest_requires_akquant(self):
        with self.assertRaisesRegex(ValueError, "AKQuant"):
            validate_research_code("def run(datasets):\n    return {'metrics': 1}\n", FLOW)

    def test_akquant_call_is_accepted(self):
        validate_research_code("import akquant as aq\ndef run(datasets):\n"
                               "    return {'metrics': aq.run_backtest(data=datasets['bars'])}\n", FLOW)

    def test_manifest_rejects_user_supplied_network_target(self):
        with self.assertRaises(ValidationError):
            DataManifest.model_validate({"sources": [{"id": "bars", "function": "stock_zh_a_hist_tx",
                "kwargs": {"url": "http://192.168.1.1"}}]})

    def test_manifest_allows_multiple_public_sources(self):
        manifest = DataManifest.model_validate({"sources": [
            {"id": "a", "function": "stock_zh_a_hist_tx", "kwargs": {"symbol": "sh600000"}},
            {"id": "b", "function": "stock_zh_a_hist_tx", "kwargs": {"symbol": "sz000001"}},
        ]})
        self.assertEqual([source.id for source in manifest.sources], ["a", "b"])


if __name__ == "__main__":
    unittest.main()
