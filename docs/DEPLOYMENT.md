# Deployment

The image contains the application, the law repositories and an index built from exactly those
repositories. Nothing is mounted at run time.

## 1. Put the corpus into the build context

```bash
rsync -a --delete /path/to/corpus/laws/ data/laws/
```

`data/laws/` is ignored by git. It must hold one directory per law with its `.git`.

## 2. Build

```bash
docker build --build-arg SNAPSHOT_DATE=2026-12-25 -t git-for-law:latest .
# or: docker compose build     (the date is set in compose.yml)
```

`SNAPSHOT_DATE` is the harvest date of the corpus (docs/DATA.md). The build runs
`scripts/build_index.py` inside the image and prints the counts and the number of excluded laws.
The build fails without the argument.

Frontend files are copied as they are in `frontend/`. There is no minification or obfuscation
step; the code is AGPL-licensed and meant to be read.

## 3. Check the image before shipping

```bash
docker run -d --name gfl-check -p 8081:8081 git-for-law:latest
python scripts/check_site.py --base http://127.0.0.1:8081 --all-versions
docker rm -f gfl-check
```

`check_site.py` exits with status 1 if any listed law does not open, if list and detail disagree
or if the totals do not add up. With `--all-versions` it opens every version of every law
(about five minutes for 23,483 versions).

The server itself refuses to start when the index does not match the directories in `data/laws/`
or when the three index files do not come from one build. The container then exits with a message
naming the cause.

## 4. Ship and run

The steps used for the image of 2026-05-24 (from the earlier deploy notes; the server was not
inspected for this document):

```bash
docker save git-for-law:latest | gzip > git-for-law.tar.gz
scp -P <port> git-for-law.tar.gz <user>@<server>:
ssh -p <port> <user>@<server> \
  "gunzip -c git-for-law.tar.gz | docker load \
   && docker rm -f git-for-law \
   && docker run -d --name git-for-law -p 8081:8081 --restart unless-stopped git-for-law:latest"
```

The public site answers through a Caddy reverse proxy (response header `via: 1.1 Caddy`); its
configuration is not part of this repository. If Caddy runs on the same host, publish the port on
the loopback interface only (`-p 127.0.0.1:8081:8081`).

## 5. Check the public site

```bash
python scripts/check_site.py --base https://git-for-law.at
curl -s https://git-for-law.at/api/meta | python -m json.tool | head -30
```

Keep the previous image on the server until this check passes
(`docker tag git-for-law:latest git-for-law:previous` before loading the new one).

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `GFL_DATA_DIR` | `<repo>/data` | directory with `laws_index.json`, `versions_index.json`, `manifest.json` |
| `GFL_LAWS_DIR` | `<GFL_DATA_DIR>/laws` | directory with the law repositories |

Health check: `GET /api/health`.

## Reverse proxy on the server (2026-12-26)

Caddy serves git-for-law.at and lex-hygiene.shop as a container with the host's Caddyfile
(`/root/Caddyfile`, upstream `172.17.0.1:8081`). It was running with `restart=no`, so any exit or
Docker restart left the sites down until a manual restart. No OOM or crash was found in its logs.

It now runs with a restart policy, a healthcheck and a watchdog:

```bash
docker run -d --name caddy --restart unless-stopped \
  -p 80:80 -p 443:443 -p 443:443/udp \
  -v /var/lib/docker/volumes/caddy_data/_data:/data \
  -v /root/Caddyfile:/etc/caddy/Caddyfile \
  -v /root/Lex:/srv/lex-hygiene \
  --health-cmd "wget -q -O /dev/null http://127.0.0.1:2019/config/ || exit 1" \
  --health-interval 30s --health-timeout 5s --health-retries 3 --health-start-period 15s \
  caddy:latest
```

The admin API listens on IPv4 only, so the healthcheck must use 127.0.0.1, not localhost.
`/usr/local/bin/caddy-watchdog.sh` restarts the container when Docker reports it unhealthy, driven
by the systemd timer `caddy-watchdog.timer` every two minutes. If the sites still become
unreachable while Caddy itself is healthy, the next suspects are the host firewall rewriting
Docker's NAT rules and the bridge address of the upstream, not the Caddy process.
