# Assignment 2 – Build & Run Procedure (Ubuntu VM)

Follow these steps **inside the Ubuntu virtual machine from Assignment 1**. Every command is run from a terminal in the VM. Lines starting with `#` are comments.

📸 marks a screenshot the report needs. The full checklist is in [step 13](#13-screenshot-checklist).

---

## 0. VM requirements

| Resource | Minimum | Recommended | Why |
|----------|---------|-------------|-----|
| vCPUs | 2 | **4** | Cloud container gets 2 CPUs, Edge 0.5 CPU, plus the OS and the test scripts |
| RAM | 4 GB | 6–8 GB | Edge limit 768 MB, Cloud limit 1 GB |
| Disk | 10 GB free | 20 GB | Docker images (~2 × 200 MB) |
| Internet | needed for the build | | `docker compose build` downloads `python:3.12-slim` and pip packages |

Change vCPUs/RAM in VirtualBox with the VM **powered off**: *Settings → System → Processor / Motherboard*. Check inside the VM:

```bash
nproc          # number of vCPUs
free -h        # memory
```

> If `nproc` says **2**, do step 4a so the Cloud container is not given more CPUs than the VM has.

---

## 1. Check Docker (installed in Assignment 1)

```bash
docker --version
docker compose version        # must be v2.x (the "compose" plugin, not old docker-compose v1)
docker run --rm hello-world
```

If `docker compose` is missing:

```bash
sudo apt update
sudo apt install -y docker-compose-plugin     # Docker's apt repo
# or, on Ubuntu 24.04 without Docker's repo:
sudo apt install -y docker-compose-v2
```

If you get `permission denied ... /var/run/docker.sock`, add yourself to the docker group, then log out and back in (or run `newgrp docker`):

```bash
sudo usermod -aG docker $USER
newgrp docker
```

---

## 2. Get the project into the VM

**Option A – git (recommended):**

```bash
sudo apt install -y git
git clone https://github.com/PriyanshiiJainn/CEC-assignment.git
cd CEC-assignment/assignment_2
```

(If the repository is private, sign in with a GitHub personal access token when prompted, or use option B.)

**Option B – shared folder / USB:** copy the `assignment_2` folder into the VM, e.g. to `~/assignment_2`, then `cd ~/assignment_2`.

Check:

```bash
ls
# README.md  INSTRUCTIONS.md  docker-compose.yml  common  edge  cloud  scripts  tests  report
```

---

## 3. Python tools on the VM (for the demo and experiment scripts)

The containers bring their own Python. The VM only needs Python for the scripts that *call* the containers and draw the graphs.

```bash
sudo apt install -y python3-venv python3-pip curl
python3 -m venv .venv
source .venv/bin/activate                    # run this again in every new terminal
pip install -r edge/requirements.txt matplotlib
```

Optional: run the unit and integration tests (about 2 s, no Docker needed):

```bash
python -m unittest discover -s tests -v      # expect: Ran 17 tests ... OK
```

---

## 4. Generate the keys (Docker secrets)

```bash
python3 scripts/generate_secrets.py
ls -l secrets/
```

This creates three random secrets in `secrets/`:

| File | Used by | Purpose |
|------|---------|---------|
| `edge_cloud_key` | Edge + Cloud | AES-256-GCM key for every Edge↔Cloud message |
| `pseudonym_key` | Edge only | HMAC key that turns patient IDs into pseudonyms |
| `edge_api_token` | Edge + you | Bearer token required by the Edge REST API |

> ⚠️ Never commit, upload or screenshot the *contents* of `secrets/`. It is already in `.gitignore` and excluded from the submission ZIP.

### 4a. (only if the VM has 2 vCPUs) lower the Cloud's CPU limit

```bash
echo "CLOUD_CPUS=1.5" > .env
```

Docker Compose reads `.env` automatically. Available knobs, with defaults: `EDGE_CPUS=0.5`, `CLOUD_CPUS=2.0`, `CLOUD_WORKERS=2`.

---

## 5. Build the two images

```bash
docker compose build
docker images | grep icu
```

📸 **Screenshot 1** – the end of the build output and the `docker images` list (`icu-edge:1.0`, `icu-cloud:1.0`).

Optional: show the Dockerfiles for the report:

```bash
cat edge/Dockerfile cloud/Dockerfile
```

---

## 6. Start the Edge and Cloud containers

```bash
docker compose up -d
docker compose ps                  # wait until both show "(healthy)", ~20-30 s
```

📸 **Screenshot 2** – `docker compose ps` with `icu-edge` and `icu-cloud` both **healthy**.

Look at the containers and networks:

```bash
docker network ls | grep icu
docker inspect icu-cloud --format '{{json .NetworkSettings.Networks}}' | python3 -m json.tool | grep -E '"icu|IPAddress'
docker compose logs cloud | grep calibrated     # cloud measured its own speed
docker compose logs edge  | grep calibrated     # edge measured its own speed
```

📸 **Screenshot 3** – networks plus the two "calibrated" log lines.

---

## 7. Check that it works

```bash
curl -s http://127.0.0.1:5000/health
# {"node":"edge","status":"ok"}

TOKEN=$(cat secrets/edge_api_token)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:5000/api/v1/status | python3 -m json.tool
```

The `cloud` block in the status output proves the Edge can reach the Cloud over the internal network.

Two security checks:

```bash
# without the token the Edge refuses the request
curl -s -X POST http://127.0.0.1:5000/api/v1/run -d '{}' -H "Content-Type: application/json"
# {"error":"unauthorized"}

# the Cloud is NOT reachable from the VM host (internal network only)
curl -s --max-time 2 http://127.0.0.1:6000/health || echo "cloud not reachable from host - correct"
```

---

## 8. Demonstrate the three strategies manually (curl)

Each call analyses one 5-minute window for 8 ICU beds over an emulated WAN link.

```bash
TOKEN=$(cat secrets/edge_api_token)
run() {   # usage: run <strategy> [network] [patients]
  curl -s -X POST http://127.0.0.1:5000/api/v1/run \
       -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
       -d "{\"strategy\":\"$1\",\"network\":\"${2:-wan}\",\"patients\":${3:-8},\"window_s\":300}" \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); m=d["metrics"]; print(json.dumps({k:d[k] for k in ("strategy_requested","strategy_executed","split","fallback","privacy","results_digest")}, indent=2)); print({k: round(m[k],4) for k in ("execution_time_s","response_time_s","alarm_latency_s","edge_compute_s","cloud_compute_s")}); print("bytes to cloud:", m.get("bytes_up",0))'
}

run local       # 📸 Screenshot 4a – Local execution
run full        # 📸 Screenshot 4b – Full offloading
run partial     # 📸 Screenshot 4c – Partial offloading
run auto        # decision engine picks the strategy
```

What to point out in the report:

- `split` shows **where** each task ran.
- `privacy.fields_sent_to_cloud` shows **what** left the Edge: nothing for local; `pid, ecg` for partial.
- The `results_digest` is **identical** for all strategies, so every strategy computed the same clinical answer.

**When / why** – ask the decision engine (dry run; nothing is executed):

```bash
for net in lan wan constrained; do
  curl -s -H "Authorization: Bearer $TOKEN" \
    "http://127.0.0.1:5000/api/v1/decision?patients=8&network=$net&window_s=300" \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print("\n'"$net"' ->", d["strategy"], d["estimates_s"]); [print("  -", r) for r in d["reasons"]]'
done
```

📸 **Screenshot 5** – decision output for the three networks.

**Task transfer seen from inside the containers:** open a **second terminal** and run:

```bash
cd ~/CEC-assignment/assignment_2        # (or wherever the project is)
docker compose logs -f                  # live logs of both containers
```

Then run `run full` / `run partial` again in the first terminal. You will see `edge.run` on the Edge and `cloud.task.done` on the Cloud for every offloaded task, with no patient data in the logs.

📸 **Screenshot 6** – the logs showing the Edge→Cloud task and the Cloud's reply.

**Docker stats live:** in the second terminal run `docker stats icu-edge icu-cloud` while you call `run local` (Edge CPU high, Cloud idle) and `run full` (Cloud CPU high).

📸 **Screenshot 7** – `docker stats` during local and during full offloading.

---

## 9. Guided demo script (all of step 8 in one go)

```bash
source .venv/bin/activate
python3 scripts/demo.py               # sections 1-5
python3 scripts/demo.py --outage      # + stops the cloud to show the automatic fallback
```

Section 3 prints an ICU dashboard (bed, NEWS2, alarms, HR, SpO₂, HRV). Section 6 (`--outage`) stops `icu-cloud`, shows that *full* and *auto* fall back to local execution with identical results, then restarts the cloud.

📸 **Screenshot 8** – the dashboard table and the "identical clinical results: YES" line.
📸 **Screenshot 9** (optional) – the fallback section.

---

## 10. Performance evaluation

Close other heavy programs in the VM. The run takes **about 10–20 minutes**; try the quick version first.

```bash
source .venv/bin/activate
python3 scripts/run_experiments.py --quick     # ~3-5 min smoke test
python3 scripts/run_experiments.py             # full run (overwrites results/)
```

| Experiment | What it varies | Shows |
|------------|----------------|-------|
| E1 | strategy (local/full/partial/auto), 8 beds, WAN, 10 reps | main comparison: execution, response and alarm latency |
| E2 | number of beds 1–32 | when offloading starts to pay off |
| E3 | network LAN / WAN / 4G | when offloading stops paying off |
| E4 | partial split (0–100 % of ECGs on the Edge) | how the split is chosen |
| E5 | 40 s of sustained load per strategy with `docker stats` | CPU and memory of each container |

At the end it prints the E1 table and **"Consistency check … PASSED"**.

📸 **Screenshot 10** – the final E1 summary and the consistency-check line.

Create the figures and tables:

```bash
python3 scripts/plot_results.py
ls results/figures
# fig1_strategies.png  fig2_timeline.png  fig3_scaling.png  fig4_network.png  fig5_split.png  fig6_resources.png
cat results/tables.md
```

Copy `results/figures/*.png` and `results/tables.md` out of the VM (shared folder, USB, or `git push` from a branch) for the report.

---

## 11. Optional experiments

**A weaker or stronger Edge device.** Re-run E1 with a different CPU limit:

```bash
EDGE_CPUS=0.25 docker compose up -d          # recreates the edge with 1/4 CPU
python3 scripts/run_experiments.py --only E1 --out results_edge025
EDGE_CPUS=1.0 docker compose up -d
python3 scripts/run_experiments.py --only E1 --out results_edge100
docker compose up -d                          # back to the defaults
```

**Longer windows:** `--window 600` (10 minutes of ECG per patient).

---

## 12. Report and submission

1. **Report:** `report/REPORT.md` is a complete draft (aim, application, tasks, tools, architecture, procedure, commands, strategies, evaluation, observations, conclusion).
   - Replace every `[[...]]` placeholder with your numbers from `results/tables.md`.
   - Insert the figures and the screenshots.
   - Add your group number and names.
   - Open it in Google Docs / Word (paste the Markdown, or open it in VS Code and use a *Markdown PDF* extension), then export as **`Group_<Number>_Assignment2.pdf`**.
2. **Source-code ZIP** (contains no keys and no results):

   ```bash
   python3 scripts/make_submission_zip.py <GroupNumber>
   # -> Group_<GroupNumber>_SourceCode_Assignment2.zip
   ```

---

## 13. Screenshot checklist

| # | What | Command (step) |
|---|------|----------------|
| 1 | Images built | `docker compose build`, `docker images \| grep icu` (5) |
| 2 | Both containers healthy | `docker compose ps` (6) |
| 3 | Networks + calibration logs | `docker network ls`, `docker compose logs … grep calibrated` (6) |
| 4a/b/c | Local, Full, Partial runs | `run local/full/partial` (8) |
| 5 | When/why decisions | decision loop (8) |
| 6 | Task transfer in logs | `docker compose logs -f` (8) |
| 7 | docker stats under load | `docker stats icu-edge icu-cloud` (8) |
| 8 | Demo dashboard + identical results | `python3 scripts/demo.py` (9) |
| 9 | Cloud outage fallback (optional) | `python3 scripts/demo.py --outage` (9) |
| 10 | Experiment summary | `python3 scripts/run_experiments.py` (10) |
| + | VM settings (vCPU/RAM) and `nproc`/`free -h` | VirtualBox settings window (0) |

---

## 14. Stop and clean up

```bash
docker compose down                     # stop and remove containers + networks
docker compose down --rmi local         # ...and remove the two images
python3 scripts/generate_secrets.py --rotate && docker compose up -d --force-recreate   # key rotation
```

---

## 15. Troubleshooting

| Symptom | Fix |
|---------|-----|
| `permission denied while trying to connect to the Docker daemon socket` | Step 1: `sudo usermod -aG docker $USER`, then log out and in |
| `secret ... not found` / container keeps restarting | Run `python3 scripts/generate_secrets.py` **in the `assignment_2` folder**, then `docker compose up -d` |
| `range of CPUs is from 0.01 to 2.00` | VM has too few vCPUs: `echo "CLOUD_CPUS=1.5" > .env` (step 4a) |
| `port is already allocated` (5000) | Another program uses port 5000: stop it, or change `127.0.0.1:5000:5000` to `127.0.0.1:5050:5000` in `docker-compose.yml` and use `--url http://127.0.0.1:5050` with the scripts |
| `Cloud node is not reachable from the edge` | `docker compose ps`; `docker compose logs cloud`; wait until it is healthy |
| `docker compose` says `unknown shorthand flag` | You have old Compose v1: install the v2 plugin (step 1) |
| Build fails at `pip install` | VM has no internet: check the VirtualBox network adapter (NAT) and `ping pypi.org` |
| `ModuleNotFoundError: matplotlib / requests` | `source .venv/bin/activate` first (step 3) |
| Edge killed (exit 137) with 32 beds | Out of memory: give the VM more RAM, or raise `mem_limit` of `edge` in `docker-compose.yml` |
| Numbers vary a lot between runs | Close other programs, keep the VM plugged in, use more repetitions: `--reps 10` |
