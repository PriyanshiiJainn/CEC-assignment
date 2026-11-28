# CC3305 Assignment 1: Virtualization & Containerization

App: **ICU Patient Monitor**, a very basic Flask web app that shows random heart rate and SpO2 for 3 ICU beds and marks abnormal ones as ALERT. It runs inside a Docker container, inside an Ubuntu VM.

Repo files:
- `app.py`: the app (dashboard at `/`, JSON at `/vitals`)
- `requirements.txt`: Python dependency (Flask)
- `Dockerfile`: how Docker builds the image

**Screenshot rule:** whenever you see 📸, take a screenshot and save it as `SSxx_name.png`. Make sure the terminal shows the command *and* its output. The report is built from these.

---

## Part A: Create the VM (VirtualBox, on your laptop)

1. Download the Ubuntu 24.04 Desktop ISO from ubuntu.com and install VirtualBox.
2. VirtualBox → **New**. Name `Ubuntu-CEC`, select the ISO, Type Linux, Ubuntu 64-bit.
3. Hardware: **4096 MB RAM, 2 CPUs**. Disk: **25 GB** (VDI, dynamically allocated).
   - 📸 `SS01_vm_wizard`: the wizard page showing RAM/CPU
   - 📸 `SS02_vm_summary`: the summary page (or the VM's Settings → System / Storage)

## Part B: Install Ubuntu (inside the VM)

4. Start the VM and go through the Ubuntu installer (normal install, erase disk is fine because it's the virtual disk).
   - 📸 `SS03_ubuntu_installing`: installer progress screen
5. After reboot, open a Terminal and run:
   ```bash
   lsb_release -a
   nproc
   free -h
   df -h /
   ```
   - 📸 `SS04_vm_config`: shows OS version, 2 CPUs, ~4 GB RAM, ~25 GB disk

## Part C: Install Docker (inside the VM)

6. ```bash
   sudo apt update
   sudo apt install -y docker.io git curl
   sudo systemctl enable --now docker
   sudo usermod -aG docker $USER
   ```
   Then **log out and log back in** (so `docker` works without `sudo`).
7. ```bash
   docker --version
   docker run hello-world
   ```
   - 📸 `SS05_docker_installed`: version and the "Hello from Docker!" message

## Part D: Build and run the app container

8. Get the code (the repo is private, so you must be added as a collaborator; use a GitHub Personal Access Token as the password when git asks):
   ```bash
   git clone https://github.com/PriyanshiiJainn/CEC-assignment.git
   cd CEC-assignment/assignment_1
   ls
   ```
9. Build the image:
   ```bash
   docker build -t icu-monitor .
   ```
   - 📸 `SS06_docker_build`: the end of the output ("Successfully built / tagged")
10. Run the container:
    ```bash
    docker run -d -p 5000:5000 --name icu icu-monitor
    docker ps
    ```
    - 📸 `SS07_docker_ps`: container is listed as "Up"
11. Open Firefox in the VM and go to `http://localhost:5000`. Refresh the page to get new readings.
    - 📸 `SS08_app_browser`: **the main "running container" screenshot**
12. ```bash
    curl http://localhost:5000/vitals
    ```
    - 📸 `SS09_app_json`

## Part E: VM vs Container comparison (inside the VM)

Write every number down; it goes into the comparison table.

**Resource utilization**
13. ```bash
    docker images icu-monitor
    docker stats --no-stream
    free -h
    ```
    - 📸 `SS10_resources`: image size (~150 MB) vs VM disk (25 GB); container RAM (~25 MB) vs VM RAM in use (`free -h`)

**Startup performance**
14. ```bash
    systemd-analyze
    time docker restart icu
    ```
    - 📸 `SS11_startup`: VM boot takes tens of seconds; container restart takes about 1 second

**Isolation**
15. ```bash
    # Kernel: same in both, because containers share the host kernel; a VM has its own
    uname -r
    docker exec icu uname -r
    # OS userspace: VM = Ubuntu, container = Debian (from the python:slim image)
    grep PRETTY /etc/os-release
    docker exec icu grep PRETTY /etc/os-release
    # Processes: the VM sees hundreds; the container sees only its own few
    ls /proc | grep -c '^[0-9]'
    docker exec icu sh -c "ls /proc | grep -c '^[0-9]'"
    # Hostname: the container has its own
    hostname
    docker exec icu hostname
    ```
    - 📸 `SS12_isolation`

16. Clean up (optional):
    ```bash
    docker stop icu && docker rm icu
    ```

---

## Report: `Group_<N>_Assignment1.pdf`

1. **Aim**
2. **Tools used**: VirtualBox, Ubuntu 24.04, Docker (docker.io), Python 3.11 + Flask
3. **Theory (short)**: virtualization, hypervisors (Type 1 vs Type 2; VirtualBox is Type 2), containers (namespaces and cgroups, shared kernel)
4. **VM configuration**: table of RAM / CPU / disk / OS, with SS01, SS02, SS04
5. **Procedure + Docker commands**: Parts A–D in order, with SS03, SS05–SS09
6. **About the app**: what it simulates and its endpoints; include the Dockerfile with a one-line explanation per instruction
7. **VM vs Container comparison**: table (size, RAM, startup time, kernel, OS, processes, isolation level) using your measured numbers, with SS10–SS12
8. **Conclusion**: VMs give stronger isolation (separate kernel) but are heavy and slow to start; containers are lightweight and start in seconds but share the kernel. This lightweight packaging is what we use for edge/cloud nodes in Assignment 2 (ICU monitoring).
