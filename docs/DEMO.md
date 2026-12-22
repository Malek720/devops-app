# Demo script — DevOps CI/CD pipeline

**Length:** about 12 minutes · **Goal:** show one code change travel from a `git push` to a running, monitored deployment, with no manual step in between.

![Architecture](architecture.png)

---

## Before the demo (do this 30 minutes ahead)

**1. Start everything**

```bash
# [host]
cd ~/devops-project/infra && vagrant up && vagrant ssh
# [vm]
minikube start --driver=docker --cpus=4 --memory=6g --disk-size=40g
kubectl get pods -A | grep -v Running    # wait until only the header line is left
~/forward.sh
```

**2. Check the last build is green.** In Jenkins, the `devops-app` job's latest build should be green. If not, click **Build Now** and wait for it.

**3. Open these browser tabs, in this order**

| # | Tab | URL |
| --- | --- | --- |
| 1 | Architecture slide | `docs/architecture.png` (or your slides) |
| 2 | GitHub repo | https://github.com/Malek720/devops-app |
| 3 | Jenkins job | http://192.168.56.10:8080/job/devops-app/ |
| 4 | SonarQube project | http://192.168.56.10:9000/dashboard?id=devops-backend |
| 5 | Docker Hub | https://hub.docker.com/repositories/malek321 |
| 6 | Application | http://192.168.56.10:8081 |
| 7 | Grafana JVM dashboard | http://192.168.56.10:3000 → *JVM (Micrometer)*, `application = backend` |

Log in to Jenkins, SonarQube, Docker Hub and Grafana now, not during the demo.

**4. Open two terminals**

- **Terminal A (host)**, in `~/devops-project/devops-app`, used for the code change.
- **Terminal B (VM)**, after `vagrant ssh`, used for `kubectl`.

**5. Start background traffic in a third terminal (VM)** so the Grafana graphs move:

```bash
APP=http://$(minikube ip):30080
while true; do curl -s $APP/api/items >/dev/null; sleep 0.5; done
```

**6. Increase the font size** in both terminals (Ctrl + `+`) and zoom the browser to 125 %.

---

## Timeline

| Time | Part | What the audience sees |
| --- | --- | --- |
| 0:00 | 1. Architecture | The slide |
| 1:30 | 2. The running app | App in the browser, an item saved to MySQL |
| 3:00 | 3. The change | Edit + `git push` |
| 3:30 | 4. Pipeline runs | Jenkins stages turning green |
| 4:30 | 5. Quality and images | SonarQube report, Docker Hub tags (while the build runs) |
| 7:00 | 6. Deployment | Pods being replaced; the change is live |
| 8:30 | 7. Kubernetes features | Scaling and self-healing |
| 10:00 | 8. Monitoring | Grafana dashboard |
| 11:00 | 9. Wrap-up | Back to the slide |

---

## 1. Architecture (0:00 – 1:30) · Tab 1

> "This project automates the whole path from code to production. A developer pushes code to GitHub. Jenkins picks it up, builds it with Maven, has SonarQube check the quality, packages a Spring Boot backend and an Angular frontend as Docker images, pushes them to Docker Hub, and deploys them to Kubernetes. Prometheus and Grafana monitor the result."

Point at the slide while you say:

- **Vagrant + Ubuntu:** "The whole environment is one Ubuntu VM created from a `Vagrantfile`, so anyone can rebuild it with `vagrant up`."
- **The 7 blue steps:** "This is the Jenkins pipeline, defined in a `Jenkinsfile` stored in the repo."
- **Minikube:** "Kubernetes runs the app in two namespaces: the application, and the monitoring stack."

---

## 2. The running app (1:30 – 3:00) · Tab 6 + Terminal B

Show the app in the browser, then save data through the API:

```bash
# Terminal B (VM)
APP=http://$(minikube ip):30080
curl -s -X POST $APP/api/items -H 'Content-Type: application/json' -d '{"name":"demo item"}'
curl -s $APP/api/items; echo
```

> "The request goes to nginx in the frontend pod, which forwards `/api` to the Spring Boot service, which stores it in MySQL. MySQL keeps its data on a persistent volume, so it survives redeployments."

Show what is running:

```bash
kubectl -n devops get pods
```

> "One MySQL pod, two frontend pods, and at least two backend pods, managed by an autoscaler."

---

## 3. The change (3:00 – 3:30) · Terminal A + Tab 6

> "Now I'll make a change, and touch nothing but Git."

```bash
# Terminal A (host)
sed -i 's|<title>.*</title>|<title>DevOps App - Live demo</title>|' frontend/src/index.html
git commit -am "Demo: change page title"
git push
```

Point at the browser tab: "Remember the current title in this tab."

---

## 4. The pipeline runs (3:30 – 4:30) · Tab 3

Within about 2 minutes a new build appears. While you wait:

> "GitHub can't reach my private VM, so Jenkins checks the repository every two minutes. In a real company this would be an instant webhook."

When the build starts, open it and point at **"Started by an SCM change"**, then at the stages:

> "Checkout, then Maven compiles and runs the unit tests. The tests use an in-memory H2 database, so the build never needs MySQL."

**If the build hasn't started after 2.5 minutes:** click **Build Now**. "Polling can lag a little; this does the same thing."

---

## 5. Quality and images (4:30 – 7:00) · Tabs 4 and 5

The build takes about 4 minutes, so fill this time with the previous build's results.

**SonarQube (Tab 4):**

> "SonarQube analysed the backend: bugs, vulnerabilities, code smells and duplication. The Quality Gate is a pass-or-fail check. If it fails, Jenkins stops before building any image, so bad code never reaches Docker Hub."

Point at **Passed** and the *Activity* history.

**Docker Hub (Tab 5):**

> "Every build pushes two images, tagged with the Jenkins build number and with `latest`. The build number is what gets deployed, so I always know exactly which version is running, and I can roll back to any earlier tag."

Go back to Jenkins (Tab 3) and show the stages reaching **Deploy**.

---

## 6. Deployment (7:00 – 8:30) · Terminal B + Tab 6

As the Deploy stage starts:

```bash
# Terminal B (VM)
kubectl -n devops get pods -w      # Ctrl+C once the new pods are Running
```

> "This is a rolling update: Kubernetes starts the new pods, waits until their health checks pass, and only then removes the old ones. Users never see downtime."

Then:

```bash
kubectl -n devops get deploy -o wide   # IMAGES column shows the new build number
~/forward.sh                            # reconnect the browser port-forwards
```

Refresh **Tab 6**: the tab title now reads **DevOps App - Live demo**.

> "From `git push` to live in about five minutes, with nobody touching a server."

---

## 7. Kubernetes features (8:30 – 10:00) · Terminal B

**Scaling:**

```bash
kubectl -n devops scale deploy/frontend --replicas=4
kubectl -n devops get pods -l app=frontend
```

> "Scaling is one command. The backend also scales itself: its autoscaler adds pods when CPU goes above 70 %."

```bash
kubectl -n devops get hpa
```

**Self-healing:**

```bash
kubectl -n devops delete pod -l app=frontend --wait=false
kubectl -n devops get pods -l app=frontend -w    # Ctrl+C when all are Running
```

> "I just deleted every frontend pod. Kubernetes noticed that the desired state wasn't met and recreated them within seconds."

Reset:

```bash
kubectl -n devops scale deploy/frontend --replicas=2
~/forward.sh
```

---

## 8. Monitoring (10:00 – 11:00) · Tab 7

> "Spring Boot exposes metrics at `/actuator/prometheus`. A ServiceMonitor tells Prometheus to collect them every 15 seconds from every backend pod, and Grafana displays them."

Point at:

- **Uptime / Start time:** "This reset a few minutes ago: that's the deployment we just did."
- **Rate and Duration:** "Live request rate and response times."
- **JVM Heap:** "Memory use for each pod. If it kept growing, we'd see a leak before users noticed."
- The **instance** dropdown: "One entry per backend pod, discovered automatically."

---

## 9. Wrap-up (11:00 – 12:00) · Tab 1

> "To sum up: one `git push` triggered a build, unit tests, a code-quality gate, two Docker images, a zero-downtime Kubernetes deployment and live monitoring, using Vagrant, Maven, Jenkins, SonarQube, Docker Hub, Kubernetes on Minikube, Spring, Angular, MySQL, Prometheus and Grafana. Everything is defined as code in this repository."

---

## If something goes wrong

| Problem | What to do on stage |
| --- | --- |
| Build doesn't start | Click **Build Now** |
| A stage fails | Open the stage log: "This is exactly why the pipeline stops; nothing broken gets deployed." Then show the previous green build. |
| Deploy is slow | Continue with section 7 on the current pods and come back to the result later |
| Browser tab won't load | Terminal B: `~/forward.sh` |
| Grafana is empty | Check the traffic loop is running; set the time range to *Last 15 minutes* |
| Everything is down | Show the slide, the last green Jenkins build, SonarQube and Docker Hub: they're all stored history |

---

## Likely questions

**Why Minikube instead of a real cluster?**
It's a full Kubernetes API on one machine. The same manifests work unchanged on a managed cluster such as GKE, EKS or AKS; only the kubeconfig changes.

**Why does Jenkins poll instead of using a webhook?**
GitHub can't reach a private VM IP. With a public Jenkins, or a tunnel such as smee.io, a GitHub webhook would trigger builds instantly.

**What happens if the Quality Gate fails?**
The pipeline stops at step 4. No image is built or pushed, and the running version stays in place.

**How would you roll back?**
Redeploy a previous image tag: `kubectl -n devops set image deploy/backend backend=malek321/devops-backend:<old-build>`, or re-run an older Jenkins build.

**Where are the secrets?**
Docker Hub and SonarQube tokens are stored as Jenkins credentials and masked in logs. The MySQL password is a Kubernetes Secret. For a real project it would come from a secret manager rather than the repo.

**Why is SonarQube a Docker container and not a pod?**
To keep Minikube's 6 GB for the application and monitoring. It's still containerised, and Jenkins reaches it on `localhost`.

**How does it scale?**
The backend has a HorizontalPodAutoscaler (2 to 4 pods at 70 % CPU). Any deployment can also be scaled manually with `kubectl scale`.
