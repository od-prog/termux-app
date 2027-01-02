# G6 — Optional local AI and remote development preflight

Run from the repository root:

~~~sh
python3 tools/optional-workstation/check.py --json
python3 tools/optional-workstation/check.py
python3 -m unittest discover -s tools/optional-workstation/tests -v
~~~

## Local AI policy

- Ollama and llama.cpp's llama-server are optional integrations, not core dependencies of CZ (this repository’s custom Termux build).
- The checker detects installed CLI tools, probes only numeric IPv4/IPv6 loopback HTTP endpoints and records CPU/RAM/home-storage capacity. Hostnames, including `localhost`, are refused so name resolution cannot redirect a probe to a non-loopback address.
- It does not download models, start services, execute inference, select a model, or claim a model fits available memory.
- Non-loopback AI endpoints are refused. There is no cloud provider or cloud fallback path.
- Loopback HTTP probes bypass environment-configured proxies and refuse redirects; a 3xx, 404 or 503 response is reported as an HTTP response from a reachable local endpoint.
- Model load/inference acceptance requires a separate explicit model choice, resource review and target-device test.

## Remote development

- SSH and SCP availability can be detected without connecting.
- --ssh-alias NAME uses a small non-executing parser for simple Host sections in the user's SSH config. It never invokes ssh -G.
- Configurations containing unsupported directives are conservatively reported as unsupported; quoted directive names are still recognized and refused. The checker does not evaluate commands or load additional configuration. Options such as ServerAliveInterval or IdentityFile are currently unsupported and therefore block parsing rather than being silently ignored.
- A remote command is attempted only when the user explicitly supplies --probe-ssh NAME. The probe uses an isolated SSH config (-F null device), batch mode, a short timeout and strict host-key checking. It does not disable host-key verification.
- An explicit SSH probe delegates authentication to OpenSSH; default identity files may be inspected during authentication. Both JSON and text reports warn about this possibility. Remote stdout and stderr are discarded rather than buffered. The checker itself never opens private-key files or prints identity-file paths.

A symlinked or non-regular SSH config file is refused, including symlinks created by dotfile managers.

## Safety and limits

This is a read-only preflight, not a claim that Ollama, llama.cpp or any model is supported on every Android/arm64 device. It never edits SSH configuration, keys, shell startup files, app data or package state. It has no cloud fallback. Core terminal, APT and package management must continue to work when all optional AI tools are absent.
