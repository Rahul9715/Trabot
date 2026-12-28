# Run Trabot 24x7 on Oracle Cloud Always Free

This sets up one small free server that runs Trabot in **paper mode**, restarts it after a crash or reboot, backs up its databases twice a day, and emails you if it goes down. The dashboard is reachable only from your own devices.

You need: an Oracle Cloud account with Mumbai or Hyderabad as its home region, a free [Tailscale](https://tailscale.com) account (the private network), and a free [Healthchecks.io](https://healthchecks.io) account (the downtime email).

## Staying at zero cost

- Pick only options marked **Always Free-eligible**, in your **home region**, and do not upgrade the account.
- The [current free limits](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) (checked December 2026) are 2 Arm CPUs and 12 GB of memory in total, 200 GB of disk, 20 GB of Object Storage and 10 TB of outbound data a month. This setup uses 1 CPU, 2 GB of memory and about 50 GB of disk.
- During the 30-day trial, anything outside those limits spends trial credit and stops when the trial ends.

## 1. Create the server

In the [Oracle console](https://cloud.oracle.com), check that the region at the top right is your home region, then open **Compute > Instances > Create instance**.

| Setting | Choose |
|---|---|
| Name | `trabot` |
| Image | Canonical Ubuntu 24.04 (not "Minimal") |
| Shape | Ampere, `VM.Standard.A1.Flex`, **1 OCPU, 2 GB memory** |
| Networking | Create new virtual cloud network, create new **public** subnet, assign a public IPv4 address |
| SSH keys | Generate a key pair, then **save the private key**. It is shown only once. |
| Boot volume | Leave the default size |

Select **Create** and copy the **public IP address** once the server is running.

- **"Out of capacity":** free Arm servers run out at times. Try another availability domain if your region offers one, or try again later.
- **Why only 2 GB:** Trabot needs well under that, and Oracle can take back a server that looks idle (see [Limits](#limits-to-know-about)). A smaller server looks less idle.

## 2. Install Trabot

On your computer, open PowerShell in the folder with the saved key:

```powershell
ssh -i .\your-key-file.key ubuntu@YOUR_PUBLIC_IP
```

If Windows says the key's permissions are too open, run this once and try again:

```powershell
icacls .\your-key-file.key /inheritance:r /grant:r "$($env:USERNAME):R"
```

Then, on the server:

```bash
curl -fsSLO https://raw.githubusercontent.com/Rahul9715/Trabot/main/deploy/oracle/install.sh
sudo bash install.sh
```

Near the end it prints a Tailscale link. Open it, sign in and approve the server. If a second link asks to enable HTTPS, approve that too. The installer finishes by printing your dashboard address, such as `https://trabot.your-network.ts.net`.

If it stops partway, fix what it reports and run it again. It keeps your settings and data.

## 3. Lock it down

1. Install [Tailscale](https://tailscale.com/download) on your computer and phone and sign in with the same account. Check that the dashboard address opens.
2. In the [Tailscale machine list](https://login.tailscale.com/admin/machines), open the menu beside `trabot` and choose **Disable key expiry**. Otherwise the server [drops off the network](https://tailscale.com/docs/features/access-control/key-expiry) when its key expires.
3. From your computer, check that `ssh ubuntu@trabot` works over Tailscale, without the key file.
4. Only then close the public door: in Oracle, open **Networking > Virtual cloud networks > your network > Security > Default security list** and delete the ingress rule for **TCP port 22**. Add it back if you ever lose access through Tailscale.

Trabot has no login of its own. Anyone you add to your Tailscale network can use the dashboard, so keep the network to yourself. Never open ports 80, 443, 8000 or 8088 in Oracle, and do not turn on Tailscale Funnel.

## 4. Turn on the downtime email

1. In Healthchecks.io, add a check with a **period of 5 minutes** and a **grace time of 15 minutes**, and copy its ping URL.
2. On the server, run `sudo trabot set HEALTHCHECK_URL` and paste the URL.
3. Run `sudo trabot status`. The check should turn green.

The server reports in every 5 minutes. You get an email if it reports a problem or goes silent, which covers Oracle removing the server.

## 5. Store backups away from the server

Backups run at 3:15 AM and 4:15 PM IST and stay on the server for 14 days. To keep copies if the server is lost:

1. In Oracle, open **Storage > Buckets**, create a **private** bucket called `trabot-backups`, Standard tier.
2. In the bucket, open **Management > Pre-authenticated requests** and create one. Target: **Bucket**. Access type: **Permit object writes**. Leave object listing off. Set the expiry a few years ahead, because the default is one week.
3. Copy the URL. It is shown only once and ends in `/o/`.
4. On the server, run `sudo trabot set BACKUP_UPLOAD_URL`, paste the URL, then run `sudo trabot backup`. It should say "Uploaded to Object Storage".

This link can add files but cannot read them. Backups are small; delete old ones from the bucket once in a while. They do not contain your API keys, so keep those in a password manager.

## 6. Add your keys

Run `sudo trabot set NAME` for each one you use. The value stays hidden, and Trabot restarts after each change.

| Setting | For |
|---|---|
| `UPSTOX_CLIENT_ID`, `UPSTOX_CLIENT_SECRET` | Upstox sign-in |
| `NVIDIA_API_KEY` or `OPENAI_API_KEY` | AI research summaries |
| `UPSTOX_ANALYTICS_TOKEN`, `ALPACA_API_KEY_ID`, `ALPACA_API_SECRET_KEY` | Indian and US stock prices (needs the stock desk from pull request 5) |

In your Upstox app settings, set the redirect URL to the one the installer printed. `sudo trabot connect` prints it again.

For features that need the daily Upstox access token, sign in each trading day, then run `sudo trabot token` and paste it. This restarts Trabot, so do it before you start the bot.

## Everyday commands

```text
sudo trabot status           Is everything healthy?
sudo trabot logs             Follow the log
sudo trabot token            Paste today's Upstox access token
sudo trabot set NAME         Change a setting
sudo trabot backup           Back up now
sudo trabot restore FILE     Go back to a backup in /var/backups/trabot
sudo trabot update           Install the latest tested version from GitHub now
```

## How new versions reach the server

Code reaches the server only from the `main` branch on GitHub:

1. A change is merged into `main`.
2. GitHub runs the checks: backend tests, dashboard build, and a full install on an Arm machine.
3. At 4:30 AM IST, when both markets are closed, the server installs the latest `main`, but only if those checks passed. It takes a backup first.
4. If the new version does not start, the server goes back to the previous one and sends one downtime email that says so.

`sudo trabot update` does the same thing straight away. It restarts Trabot, so run it outside market hours. Changes made by hand to files in `/opt/trabot` are overwritten by the next update. Settings and keys stay on the server and never go to GitHub.

To pause automatic installs, run `sudo systemctl disable --now trabot-deploy.timer`.

This relies on the repository being public. If you make it private, the server needs a read-only key first.

## Limits to know about

- **A restart leaves the bot stopped with the kill switch on.** This is Trabot's existing safety behaviour. The older intraday engine also keeps open paper trades in memory only, so a restart clears them. The audit history and the stock desk's database are kept. The downtime email does not tell you that the bot is stopped, because that is a normal state.
- **Oracle can take back idle servers.** It may do so when, over 7 days, CPU (95th percentile), network and memory use are all under 20%. A 2 GB server should stay above 20% on memory, but that is an estimate until it is measured on the real server. Check **Memory utilization** under the instance's metrics after a day. If the server is removed, repeat steps 1 to 6 and restore the latest backup.
- **Paper only.** The server forces `APP_MODE=paper` and `LIVE_TRADING_ENABLED=false`, whatever is in the settings file. Real orders would also need a fixed IP address registered with Upstox, which this setup does not create.
- **Operating system:** Ubuntu installs security updates by itself but does not reboot by itself. Run `sudo reboot` on a weekend every month or so.

## What runs where

| Piece | Purpose | Listens on |
|---|---|---|
| Tailscale Serve | HTTPS and private access | your Tailscale network only |
| Caddy | Dashboard files, passes `/api` to the backend, refuses requests sent by other websites | `127.0.0.1:8088` |
| `trabot.service` | Backend, one process, cannot write outside its data folder | `127.0.0.1:8000` |
| `trabot-searxng.service` | Web search for research | `127.0.0.1:8080` |
| `trabot-health.timer`, `trabot-backup.timer`, `trabot-deploy.timer` | Checks, backups and deployment | nothing |

Settings are in `/etc/trabot`, databases in `/var/lib/trabot`, code in `/opt/trabot`. To install a different branch, run `sudo TRABOT_BRANCH=name bash install.sh`.
