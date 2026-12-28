# Run Trabot 24x7 on Oracle Cloud Always Free

This sets up one small free server that runs Trabot, in **paper mode** unless you decide otherwise, restarts it after a crash or reboot, backs up its databases twice a day, and emails you if it goes down. The dashboard is reachable only from your own devices.

You need: an Oracle Cloud account with Mumbai or Hyderabad as its home region, a free [Tailscale](https://tailscale.com) account (the private network), and a free [Healthchecks.io](https://healthchecks.io) account (the downtime email).

## Staying at zero cost

- Pick only options marked **Always Free-eligible**, in your **home region**, and do not upgrade the account.
- The [current free limits](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) (checked December 2026) are 2 Arm CPUs and 12 GB of memory in total, two 1 GB AMD servers, 200 GB of disk, 20 GB of Object Storage and 10 TB of outbound data a month. This setup uses 1 CPU, 2 GB of memory and about 50 GB of disk.
- During the 30-day trial, anything outside those limits spends trial credit and stops when the trial ends.

## 1. Create the server

The quickest way is a script. In the [Oracle console](https://cloud.oracle.com), open **Cloud Shell** (the terminal icon at the top right) and run:

```bash
curl -fsSL https://raw.githubusercontent.com/Rahul9715/Trabot/main/deploy/oracle/create-server.sh | bash
```

It tries the free Arm server first (2 GB), then the free AMD one (1 GB), and stops if another server exists. If Oracle has neither, run it again later. It prints an `ssh` command to run in the same Cloud Shell, where the server's key stays. Then go to [step 2](#2-install-trabot) and run only the last two commands.

To create the server by hand instead, check that the region at the top right is your home region, then open **Compute > Instances > Create instance**.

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
- **AMD instead of Arm:** `VM.Standard.E2.1.Micro` is also Always Free and has 1 GB of memory. Trabot used about 37% of it when first installed.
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

5. Open the dashboard and create your login: run `sudo trabot setup-code` on the server, enter that code, and set a password and an authenticator app. Save the recovery codes. If you lose your phone, run `sudo trabot reset-login`.

Keep your Tailscale network to yourself. Never open ports 80, 443, 8000 or 8088 in Oracle, and do not turn on Tailscale Funnel.

## 4. Turn on the downtime email

1. In Healthchecks.io, add a check with a **period of 5 minutes** and a **grace time of 15 minutes**, and copy its ping URL.
2. On the server, run `sudo trabot set HEALTHCHECK_URL` and paste the URL.
3. Run `sudo trabot status`. The check should turn green.

The server reports in every 5 minutes. You get an email if it reports a problem or goes silent, which covers Oracle removing the server.

**Get an email when a trade needs you.** Add a second check called "Trabot trades", with the same period and grace time, and save its ping URL with `sudo trabot set HEALTHCHECK_TRADES_URL`. It fails while, for example, a stop can't sell because the Upstox login has ended, or Trabot has halted trading itself. The email says only how many problems are open, never which shares. Set this up before you turn on real orders. Healthchecks.io emails when a check changes, not every five minutes.

## 5. Store backups away from the server

Backups run at 3:15 AM and 4:15 PM IST and stay on the server for 14 days. To keep copies if the server is lost:

1. In Oracle, open **Storage > Buckets**, create a **private** bucket called `trabot-backups`, Standard tier.
2. In the bucket, open **Management > Pre-authenticated requests** and create one. Target: **Bucket**. Access type: **Permit object writes**. Leave object listing off. Set the expiry a few years ahead, because the default is one week.
3. Copy the URL. It is shown only once and ends in `/o/`.
4. On the server, run `sudo trabot set BACKUP_UPLOAD_URL`, paste the URL, then run `sudo trabot backup`. It should say "Uploaded to Object Storage".

This link can add files but cannot read them. Backups are small; delete old ones from the bucket once in a while. They do not contain your API keys, dashboard login or Upstox session, so keep those in a password manager.

## 6. Add your keys

Run `sudo trabot set NAME` for each one you use. The value stays hidden, and Trabot restarts after each change.

| Setting | For |
|---|---|
| `UPSTOX_CLIENT_ID`, `UPSTOX_CLIENT_SECRET` | Upstox sign-in |
| `NVIDIA_API_KEY` or `OPENAI_API_KEY` | AI research summaries |
| `UPSTOX_ANALYTICS_TOKEN`, `ALPACA_API_KEY_ID`, `ALPACA_API_SECRET_KEY` | Indian and US stock prices |

In your Upstox app settings, set the redirect URL to the one the installer printed. `sudo trabot connect` prints it again.

Get the Analytics Token from the **Analytics** tab of your [Upstox developer apps](https://account.upstox.com/developer/apps#analytics). It only reads prices and lasts one year, so note the expiry date.

The Analytics Token also runs the live NSE feed on the Dashboard tab, which connects by itself. The older intraday engine still needs the same value in `UPSTOX_ACCESS_TOKEN` for its other price requests: set it with `sudo trabot token`.

## Everyday commands

```text
sudo trabot status           Is everything healthy?
sudo trabot logs             Follow the log
sudo trabot set NAME         Change a setting
sudo trabot backup           Back up now
sudo trabot restore FILE     Go back to a backup in /var/backups/trabot
sudo trabot setup-code       Show the code for the first dashboard login
sudo trabot update           Install the latest tested version from GitHub now
```

## Real orders

Skip this while you are on paper. Read [`docs/LIVE_TRADING.md`](../../docs/LIVE_TRADING.md) in full first.

1. **Get a fixed address.** Upstox accepts orders only from an address you register, and lets you change it once a week. The address you got in step 1 is lost if the server is deleted, so swap it for a reserved one first:
   - In Oracle, open your instance's **Attached VNICs > primary VNIC > IPv4 addresses**, edit the address, choose **No public IP** and save.
   - Edit it again, choose **Reserved public IP**, create a new one and save. The menu names can differ slightly.
   - The internet connection drops for a moment. Do this outside market hours.
   - Oracle's Always Free page does not mention reserved addresses. Other guides say they are free while in use, so check **Billing > Cost analysis** a day later.
2. **Register it.** Run `sudo trabot ip` and enter that address in your Upstox app. If you rebuild the server, attach the same reserved address again. Do not send this server's traffic through a Tailscale exit node, because that changes the address.
3. **Allow real orders on the server.** Run `sudo trabot live on` and type the phrase. This is the only place that turns it on.
4. **Switch in the dashboard.** Trading stays on paper until you also choose real money in the Stocks tab.

To stop new real trades, use **Back to paper** in the dashboard: it keeps the stops on shares you still hold. `sudo trabot live off` also stops those stops, so use it only once you hold nothing. It warns you if you do.

While real orders are allowed, the server does not install new versions by itself. Run `sudo trabot update` when both markets are closed.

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
- **Real orders are off** until you follow [Real orders](#real-orders). `LIVE_TRADING_ENABLED` in the settings file has no effect.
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
