# Step 7: Verify live LLM behavior (opt-in)

The ordinary evaluation and CI use deterministic extraction and mock LLM clients. They do **not** prove a real provider model works. The explicit probe below fails if the API quietly falls back to deterministic mode, so a successful synthetic run is not mistaken for live verification.

## On your Mac, from the repository root

1. Open Docker Desktop. Use an isolated synthetic demo; never paste real customer data into this test.
2. In the terminal, enter your own OpenAI key without echoing it. Do not send it in chat, paste it into published files, or commit it:

```bash
# Works in macOS zsh or bash via this subprocess; no credential in shell history.
bash -c 'read -r -s -p "OpenAI API key: " OPENAI_API_KEY; echo; export OPENAI_API_KEY; FORGE_LLM_PROVIDER=openai ./scripts/start.sh lite'
```

The key is passed only to the local API container. Compose can also read an ignored local .env file; never include that file in a screenshot, PR or log. The default configured model is gpt-4o-mini; override OPENAI_MODEL only if your account has access. No external OpenAI email or customer messages are sent. 

3. Run the verifier. It issues three logical provider-backed requests (provider retry attempts may also occur), which may incur usage charges:

```bash
python3 scripts/verify_live_llm.py --confirm-live
```

The probe uses a loopback demo URL, creates two synthetic RFQs, and asks a read-only inventory question. It requires actual provider-specific extraction mode and `plan.source=llm` with the matching provider; verifies exact SKUs, quantities, source evidence and delivery details; ensures incomplete quantity routes to clarification; checks the MCP inventory tool succeeded. It never approves, sends or accepts quotations. It leaves the two demo RFQs and the assistant conversation in the local database.

If the probe fails, check the selected OpenAI model, API billing/access, connectivity and server logs. Do not report the live path as verified until it passes. The ordinary CI tests the probe's validation logic without contacting OpenAI.

4. To remove the key from the container environment, restart without the key (also remove it from an ignored .env file if set there):

```bash
./scripts/start.sh stop
(
  export OPENAI_API_KEY=''
  export GROQ_API_KEY=''
  export FORGE_LLM_PROVIDER=openai
  ./scripts/start.sh lite
)
```

No key was used to build the probe or run its mock contract tests.

## Alternative: Groq free tier

Create a key at [GroqCloud API Keys](https://console.groq.com/keys). The free tier has model-specific request/token limits; check your account's [limits](https://console.groq.com/settings/limits). Stay on the free plan if you do not want usage charges. The default Groq model `openai/gpt-oss-120b` supports strict structured outputs. The assistant still executes the existing MCP tools locally, and product embeddings remain local by default. No OpenAI key is required for this path.

Use a fresh isolated synthetic demo. Stop the normal stack to free its ports without removing its volumes, then enter the key at the hidden prompt. Copy the Terminal command first; only copy the actual Groq key after the hidden prompt appears, otherwise copying the command overwrites the key in your clipboard:

```bash
./scripts/start.sh stop
bash -c 'read -r -s -p "Groq API key: " GROQ_API_KEY; echo; export GROQ_API_KEY; FORGE_LLM_PROVIDER=groq GROQ_MODEL=openai/gpt-oss-120b OPENAI_API_KEY= COMPOSE_PROJECT_NAME=forgeai-groq-verify ./scripts/start.sh lite'
python3 scripts/verify_live_llm.py --provider groq --base-url http://127.0.0.1:8000 --confirm-live
```

The Groq probe pauses 60 seconds between its three requests to reduce free-tier rate-limit errors (use `--pace-seconds` if needed). It requires two `extraction_mode=groq` responses and a validated Groq assistant plan; a fallback or OpenAI response fails. Only synthetic RFQs go to Groq; do not use real customer data for verification. On account rate limits or unavailable model errors, check the Groq console and retry later; actual provider success is not proven by mocked CI.

If Groq returns HTTP 403 / Cloudflare error 1010, the API edge has denied the client signature before a successful provider response. ForgeAI now sends a descriptive product/version User-Agent rather than the default Python urllib identifier. This does not impersonate a browser or change access controls. If the denial persists, contact Groq support through the GroqCloud console; do not retry indefinitely or report the live test as passed. The extraction fallback warning and agent trace report the HTTP status without recording the provider response body or API key.

When done, remove the container holding the key and return to the normal demo (volumes preserved):

```bash
COMPOSE_PROJECT_NAME=forgeai-groq-verify ./scripts/start.sh stop
(
  export OPENAI_API_KEY=''
  export GROQ_API_KEY=''
  export FORGE_LLM_PROVIDER=openai
  ./scripts/start.sh lite
)
```
