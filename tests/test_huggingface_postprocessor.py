"""Hugging Face pages through the HTML path, from real captures (tests/fixtures/huggingface/README.md)."""

from pathlib import Path

from fetchaller.content.html import _html_to_markdown_sync

FIXTURES = Path(__file__).parent / "fixtures" / "huggingface"
PHI2_URL = "https://huggingface.co/microsoft/phi-2"
LLAMA_URL = "https://huggingface.co/meta-llama/Llama-3.3-70B-Instruct"
FINEWEB_URL = "https://huggingface.co/datasets/HuggingFaceFW/fineweb"
ORG_URL = "https://huggingface.co/meta-llama"


def _render(name: str, url: str) -> str:
    return _html_to_markdown_sync((FIXTURES / name).read_text(encoding="utf-8"), url=url)[0]


class TestModelCard:
    def test_card_is_kept_and_the_hub_chrome_is_removed(self):
        md = _render("model_microsoft_phi-2.html", PHI2_URL)

        assert "## Model Summary" in md
        assert "Phi-2 is a Transformer with **2.7 billion** parameters." in md
        for chrome in (
            "Search models, datasets, users",
            "Hugging Face's logo",
            "pipeline_tag=",
            "Use this model",
            "Inference Providers",
            "Files info",
            "Follow Microsoft",
            "23.9k",
            "Deploy",
            "isn't deployed",
            # The task and library filter tags under the title.
            "[Text Generation]",
            "[Transformers]",
        ):
            assert chrome not in md, chrome

    def test_a_number_before_the_word_model_is_not_a_derivative_count(self):
        """The derivative-count cleanup (``[953 models](...)``) matched "2 model" in "the Phi-2 model is best
        suited..." and ran on to the next ")", deleting the card's prompt formats and its sample code (2026-12-10).
        The same cut took "4 models mark the beginning..." out of meta-llama's organization card."""
        md = _render("model_microsoft_phi-2.html", PHI2_URL)
        assert "the Phi-2 model is best suited for prompts using the QA format" in md
        assert "from transformers import AutoModelForCausalLM, AutoTokenizer" in md

        org = _render("org_meta-llama.html", ORG_URL)
        assert "These Llama 4 models mark the beginning of a new era" in org

    def test_gated_model_license_gate_is_removed(self):
        md = _render("model_meta-llama_llama-3.3-70b-instruct.html", LLAMA_URL)

        assert "You need to agree to share your Hugging Face information" not in md
        assert "LLAMA 3.3 COMMUNITY LICENSE AGREEMENT" not in md
        assert "Prohibited Uses" not in md
        assert "## Model Information" in md
        assert "The Meta Llama 3.3 multilingual large language model (LLM)" in md


class TestDatasetAndOrganization:
    def test_dataset_viewer_is_removed_and_the_card_kept(self):
        md = _render("dataset_huggingfacefw_fineweb.html", FINEWEB_URL)

        assert "Subset (114)" not in md
        assert "default (25.9B rows)" not in md
        assert "Search is not available for this dataset" not in md
        assert "> 15 trillion tokens of the finest data the 🌐 web has to offer" in md

    def test_organization_activity_is_removed_and_its_card_kept(self):
        md = _render("org_meta-llama.html", ORG_URL)

        assert "### Recent Activity" not in md
        assert "### Team members" not in md
        assert "None defined yet." not in md
        assert "Welcome to the official Hugging Face organization for Llama" in md
