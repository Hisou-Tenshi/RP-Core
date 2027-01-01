# Provider site names and Actions secret migration

Route IDs and labels use upstream site names: `dragon` (Dragon), `codeyu`
(Codeyu), `fireworks_pro` (Fireworks DeepSeek Pro), `mumu` (MUMU), `rapidapi`
(RapidAPI.cc) and `official`.
Claude only uses the Dragon proxy plus OpenRouter and the official endpoint; GPT
uses Dragon only; Grok keeps a single Codeyu proxy route. Gemini and DeepSeek try
RapidAPI.cc first, then MUMU, then their remaining proxies and the official
endpoint (OpenRouter stays last). RapidAPI.cc and MUMU use separate credentials
per protocol: `GEMINI_RAPIDAPI_API_KEY` serves Gemini over the native Google
protocol at `https://rapidapi.cc`, while `DEEPSEEK_RAPIDAPI_API_KEY` serves
DeepSeek over the OpenAI protocol at `https://rapidapi.cc/v1`
(`DEEPSEEK_RAPIDAPI_BASE_URL`); `GEMINI_MUMU_API_KEY` serves Gemini over the
native Google protocol at
`https://api.mutoken.vip` (`GEMINI_MUMU_BASE_URL`), while `DEEPSEEK_MUMU_API_KEY`
serves DeepSeek over the OpenAI protocol at `https://api.mutoken.vip/v1`
(`DEEPSEEK_MUMU_BASE_URL`). Both rewrite registered model IDs through
`provider_model_routes.mumu` and `provider_model_routes.rapidapi`, including
non-generating health probes (the probe sends
the supplier-side alias and records results under the registry model ID) (for example `deepseek-flash` → `deepseek-v4.1-flash`
and `gemini-4-carbon` → `gemini-4-carbon-agy`). Renaming does not change request
protocols.

The console uses **checked = enabled**. Unchecking disables a route; checking it
again enables it. The persisted `path_policies.disabled` array keeps its existing
meaning. An empty array means every configured route is enabled. A route still
needs its credential and must pass the existing health gate to be attempted.

## New secret names

Use `PROVIDER_SITE_API_KEY`. The same names are passed by the instance,
health probe, and full-validation workflows. Keys remain separate per provider;
no official key is reused as a proxy credential.

For the current installation, create these **repository secrets in
`Hisou-Tenshi/RP-Core` → Settings → Secrets and variables → Actions → Secrets**.
Do not create them in Tenshi, Calling, or Vercel. The replacement keys can use
the same values as their corresponding old secrets; the added Grok Codeyu key
uses the value you configured separately.

| Previously used secret | New secret |
|---|---|
| `GEMINI_PROXY_KEY` | `GEMINI_CODEYU_API_KEY` |
| Newly added | `GROK_CODEYU_API_KEY` |

Gateway secrets added for Dragon (`sk-...` values are stored only in
Actions secrets, never in the public catalog):

| Provider | Gateway | Secret |
|---|---|---|
| Claude | Dragon | `CLAUDE_DRAGON_API_KEY` |
| GPT | Dragon | `GPT_DRAGON_API_KEY` |
| Gemini | Dragon | `GEMINI_DRAGON_API_KEY` |
| Grok | Dragon | `GROK_DRAGON_API_KEY` |
| DeepSeek | Dragon | `DEEPSEEK_DRAGON_API_KEY` |
| GLM | Dragon | `GLM_DRAGON_API_KEY` |
| Kimi | Dragon | `KIMI_DRAGON_API_KEY` |
| Kimi | Official | `KIMI_API_KEY` (reserved; Kimi models are registered but not scheduled yet) |
| DeepSeek | MUMU | `DEEPSEEK_MUMU_API_KEY` (enables the MUMU OpenAI-protocol route; `DEEPSEEK_MUMU_BASE_URL` defaults to `https://api.mutoken.vip/v1`) |
| Gemini | MUMU | `GEMINI_MUMU_API_KEY` (enables the MUMU Google-protocol route; `GEMINI_MUMU_BASE_URL` defaults to `https://api.mutoken.vip`) |
| Gemini | RapidAPI.cc | `GEMINI_RAPIDAPI_API_KEY` (enables the RapidAPI.cc Google-protocol route; `GEMINI_RAPIDAPI_BASE_URL` defaults to `https://rapidapi.cc`, routed with `api_version=v1beta` and model map `provider_model_routes.rapidapi`, first in Gemini path order and included in native audio/video paths) |
| DeepSeek | RapidAPI.cc | `DEEPSEEK_RAPIDAPI_API_KEY` (enables the RapidAPI.cc OpenAI-protocol route; `DEEPSEEK_RAPIDAPI_BASE_URL` defaults to `https://rapidapi.cc/v1`, model map `provider_model_routes.rapidapi`, first in DeepSeek path order) |

`CLAUDE_DRAGON_BASE_URL` and the matching provider base URLs have public
defaults (`https://newapi.dragon3api.com`), so only the keys need to be stored.

Claude's Codeyu proxy tiers were retired: the `CLAUDE_PROXY_KEY_*` secrets,
the `CLAUDE_CODEYU_*` environment variables and the `codeyu_base` /
`codeyu_prime` / `codeyu_max` routes are no longer read. GPT's Codeyu proxy was
also retired: `GPT_CODEYU_API_KEY`, `GPT_CODEYU_BASE_URL` and the `codeyu` GPT
route are no longer read; GPT only uses Dragon.

The registered `tenshi` instance runs in the `tenshi` GitHub Environment. There
are currently no secrets in that Environment, so repository secrets are used.
Forks can use Environment secrets to isolate different instances; an Environment
secret with the same name takes precedence. The separate manual full-validation
workflow uses repository secrets.

## Public endpoint settings

Proxy URLs live in the public model catalog and remain editable through the
console. Gemini Codeyu uses `https://codeyu.shop`; Grok Codeyu uses
`https://codeyu.shop/v1`. Gemini RapidAPI.cc uses `https://rapidapi.cc` (Google native
protocol, `/v1beta` via SDK `api_version`) and sits first in the default Gemini path
order (`rapidapi` → `mumu` → `dragon` → `codeyu` → `official`). DeepSeek RapidAPI.cc
uses `https://rapidapi.cc/v1` (OpenAI protocol) and sits first in the default DeepSeek
path order (`rapidapi` → `mumu` → `dragon` → `official`). Gemini Dragon also uses
the native Google protocol (`https://newapi.dragon3api.com`, `/v1beta`) and native model
IDs, so both are eligible for native audio/video turns. Codeyu is unchanged and kept
in its existing position for remaining credit. No provider URL needs to be stored as
an Actions secret or variable.

Official provider keys, OpenRouter, MagmaRouter, Telegram and GitHub secrets keep
their current names. Vercel needs no provider credentials.

## Cutover order

1. Keep the old secrets while the deployed workflows still use their old names.
2. Add the replacement repository secrets.
3. Verify names/scopes and the reviewed code locally; commit and publish the code
   only after the replacement settings are ready.
4. Run the public non-generating health probe, inspect the new site-labelled
   routes, then confirm the next real dialogue uses the new configuration.
5. Remove obsolete numbered secrets after successful cutover. Do not paste key
   values into chat, commits, test reports, workflow inputs, or logs.

Historical call counters accept old numbered route IDs and aggregate them under
the new site IDs. The console also displays old health snapshots with site names
and matches their history strips across the rename. Historical health files and
private conversations are not rewritten.
