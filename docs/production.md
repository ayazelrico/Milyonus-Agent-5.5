# Production deployment checklist

Milyonus is safe by default, but a public deployment should verify each of these
(PLAN §12). Most map directly to a config or environment setting.

1. **Never set `gateway_allow_all_users = true`.** The gateway prints a loud
   warning at startup if it is on. Keep default-deny + DM pairing.
2. **Run the hardened image** (`deploy/Dockerfile` / `deploy/compose.yaml`):
   read-only rootfs, non-root, `cap_drop: ALL`, `no-new-privileges`, `pids_limit`.
   That image is the agent process. `docker compose -f deploy/compose.yaml up -d`
   starts service `milyonus` only: no Docker client in the image, no host
   socket. `security.sandbox_backend = "docker"` is separate: each `run_shell`
   runs in its own one-shot container, and the command is not run if Docker is
   missing. Profile `sandbox` is the opt-in that mounts the host socket and
   sets `MILYONUS_SANDBOX_BACKEND=docker`. That socket can start containers on
   the host. Profile `ssh` exits and does not start sshd. See [docker.md](docker.md).
3. **Constrain resources** — set container memory/CPU limits.
4. **Store secrets in `~/.milyonus/.env` with `chmod 600`.** Never in
   `config.toml`, never in the repo. `milyonus doctor` checks the permission.
5. **Enable DM pairing** and hand out codes out-of-band. Codes expire in 1 hour.
6. **Audit the command allowlist** and the RiskEngine decisions periodically.
7. **Do not point the workspace at sensitive directories.** The agent's file
   tools are confined to the workspace root you pass to `gateway start`.
8. **Do not run the gateway as root.** Use the `milyonus` system user.
9. **Watch the logs** (`~/.milyonus/logs/`, or the gateway's stdout) and the
   memory audit ledger: `milyonus audit verify` should always pass.
10. **Keep up to date** and re-run `uv run pytest -q` after upgrades.

## Verifying integrity

```bash
milyonus audit verify     # hash-chained memory ledger intact?
milyonus memory pending   # anything stuck in quarantine?
milyonus memory diff --since 7d   # what did it learn recently?
```
