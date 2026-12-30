# Step 7: Verify live LLM behavior (opt-in)

The ordinary evaluation and CI use deterministic extraction and mock LLM clients. They do **not** prove a real OpenAI model works. The explicit probe below fails if the API quietly falls back to deterministic mode, so a successful synthetic run is not mistaken for live verification.

## On your Mac, from the repository root

1. Open Docker Desktop. Use an isolated synthetic demo; never paste real customer data into this test.
2. In the terminal, enter your own OpenAI key without echoing it. Do not send it in chat, paste it into published files, or commit it:

```bash
# Works in macOS zsh or bash via this subprocess; no credential in shell history.
bash -c 'read -r -s -p "OpenAI API key: " OPENAI_API_KEY; echo; export OPENAI_API_KEY; ./scripts/start.sh lite'
```

The key is passed only to the local API container. Compose can also read an ignored local .env file; never include that file in a screenshot, PR or log. The default configured model is gpt-4o-mini; override OPENAI_MODEL only if your account has access. No external OpenAI email or customer messages are sent. 

3. Run the verifier. It issues three logical provider-backed requests (provider retry attempts may also occur), which may incur usage charges:

```bash
python3 scripts/verify_live_llm.py --confirm-live
```

The probe uses a loopback demo URL, creates two synthetic RFQs, and asks a read-only inventory question. It requires actual `extraction_mode=openai` and `plan.source=llm`; verifies exact SKUs, quantities, source evidence and delivery details; ensures incomplete quantity routes to clarification; checks the MCP inventory tool succeeded. It never approves, sends or accepts quotations. It leaves the two demo RFQs and the assistant conversation in the local database.

If the probe fails, check the selected OpenAI model, API billing/access, connectivity and server logs. Do not report the live path as verified until it passes. The ordinary CI tests the probe's validation logic without contacting OpenAI.

4. To remove the key from the container environment, restart without the key (also remove it from an ignored .env file if set there):

```bash
./scripts/start.sh stop
env OPENAI_API_KEY= ./scripts/start.sh lite
```

No key was used to build the probe or run its mock contract tests.
