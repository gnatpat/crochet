# Deployment

This app is deployed with [npd](https://github.com/gnatpat/npd).

- `npd.toml` at the repo root is the whole deploy config: the start command, the
  route it is served under, and the names of any secrets.
- **Pushing to `main` deploys it.** `.github/workflows/deploy.yml` just asks the
  server to pull this repo and restart; nothing is built or uploaded by CI.
- Run it the way it runs in production with `npd dev --prefix`. Local secret
  values go in `.env` (gitignored) — never in `npd.toml`, which only ever holds
  secret *names*.
- Adding a new name under `[secrets]` makes the next automated deploy fail on
  purpose, until the value is entered on the server once.
- Please do not add a second deploy mechanism (Dockerfile, deploy script, CI
  deploy step) without asking.
