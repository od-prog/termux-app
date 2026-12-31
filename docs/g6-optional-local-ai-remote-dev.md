# G6 — Optional local AI and remote development preflight

Run from the repository root:

```sh
python3 tools/optional-workstation/check.py --json
python3 -m unittest discover -s tools/optional-workstation/tests -v
```

## Local AI policy

- Ollama and llama.cpp's `llama-server` are optional integrations, not core CZ dependencies.
- The checker detects installed CLI tools, probes only loopback HTTP endpoints and records CPU/RAM/home-storage capacity.
- It does not download models, start services, execute inference, select a model, or claim a model fits available memory.
- Non-loopback AI endpoints are refused. There is no cloud provider or cloud fallback path.
- Model load/inference acceptance requires a separate explicit model choice, resource review and target-device test.

## Remote development

- SSH and SCP availability can be detected without connecting.
- `--ssh-alias NAME` parses the user's existing SSH config without printing identity-file paths or reading private-key contents.
- A remote command is attempted only when the user explicitly supplies `--probe-ssh NAME`. The probe uses batch mode, a short timeout and strict host-key checking; it never disables host-key verification.

## Safety and limits

This is a read-only preflight, not a claim that Ollama, llama.cpp or any model is supported on every Android/arm64 device. It never edits SSH configuration, keys, shell startup files, app data or package state. It has no cloud fallback. Core terminal, APT and package management must continue to work when all optional AI tools are absent.
