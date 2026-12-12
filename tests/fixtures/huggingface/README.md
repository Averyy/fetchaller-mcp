# Hugging Face captures

Real pages read anonymously through fetchaller's `fetch_url` on wafer 0.7.22 on 2026-12-10, HTTP 200.

- `model_microsoft_phi-2.html`: https://huggingface.co/microsoft/phi-2
- `model_meta-llama_llama-3.3-70b-instruct.html`: https://huggingface.co/meta-llama/Llama-3.3-70B-Instruct
  (a gated model: the license gate is in the page)
- `dataset_huggingfacefw_fineweb.html`: https://huggingface.co/datasets/HuggingFaceFW/fineweb (JSON-LD removed;
  dataset viewer rows after the first six removed)
- `org_meta-llama.html`: https://huggingface.co/meta-llama

Trimming only: inline scripts (data scripts kept), styles, SVGs, `<link>`s, comments and the `data-props`
attributes (component JSON nothing in fetchaller reads) removed. The IP addresses in the FineWeb card are the
card's own text.
