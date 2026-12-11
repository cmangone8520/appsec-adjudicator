# Setting up AppSec Adjudicator on Windows 11

AppSec Adjudicator sorts the vulnerabilities an AI code scanner such as Mythos reports into true and false positives. Two different LLMs, a champion and a challenger, investigate each finding in your application's code. You use it in your web browser at http://localhost:5230.

- **Written for:** December 2026.
- **Time:** about 30 minutes, most of it installing WSL and the requirements.

## How it runs on Windows

The app's scripts are written for macOS and Linux, so on Windows 11 it runs inside **WSL** (Windows Subsystem for Linux), a Linux system built into Windows. You type commands in an **Ubuntu** terminal and use the app in your normal Windows browser.

Throughout this guide:
- **PowerShell** means a Windows PowerShell or Terminal window.
- **Ubuntu** means the Ubuntu terminal that WSL installs.

## Before you start: check with IT

This is a work computer, so check these first:

- **WSL:** installing it needs administrator rights, and some companies turn it off. Ask IT if `wsl --install` is blocked.
- **Sending source code to AI providers:** the judges send the code they read to the model provider you choose (Anthropic, OpenAI, Google, or a cloud platform such as Bedrock, Vertex AI or Foundry). Use only providers your company approves for source code. A model on an OpenAI-compatible server inside the company network, such as Ollama or vLLM, keeps the code there.
- **Credentials:** use keys or sign-ins meant for this computer, or company ones if that's the policy, rather than copying personal keys.
- **GitHub:** private repositories need a fine-grained, read-only token. Check whether your company issues these, and whether you use GitHub Enterprise Server (then you also need its host name).
- **The network:** see [Company networks](#company-networks).

## 1. Install WSL and Ubuntu

In **PowerShell, run as administrator** (right-click Terminal, then **Run as administrator**):

```powershell
wsl --install
```

Restart Windows when asked. After the restart, Ubuntu opens and asks you to create a Linux user name and password. They don't need to match your Windows ones. You'll need the password for `sudo` commands.

To open Ubuntu later, choose **Ubuntu** from the Start menu or from the Terminal's tab menu.

## 2. Install the requirements in Ubuntu

| Software | Version needed | Tested with |
|---|---|---|
| Python | 3.11 or later | 3.14 |
| Node.js (with npm) | 22.12 or later | 24.14.1 |
| Git | any recent version | |

**Python and Git.** In **Ubuntu**:

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git curl
python3 --version     # must be 3.11 or later
```

**Node.js.** Ubuntu's own Node.js is usually too old, so install it with nvm:
1. Follow the install command at https://github.com/nvm-sh/nvm#installing-and-updating.
2. Close and reopen Ubuntu.
3. Run:

```bash
nvm install --lts
node --version        # must be 22.12 or later
```

## 3. Get the code

In **Ubuntu**, clone the repository you keep AppSec Adjudicator in:

```bash
mkdir -p ~/code && cd ~/code
git clone <repository URL> appsec-adjudicator
cd appsec-adjudicator
```

- **Clone inside Ubuntu, into your Linux home folder,** as above. Code cloned with Git for Windows, or kept under `/mnt/c/`, gets Windows line endings and slow file access, which breaks the scripts.
- **To see the files in Windows Explorer,** run `explorer.exe .` in Ubuntu, or go to `\\wsl.localhost\Ubuntu\home\<your Linux user>\code\appsec-adjudicator`.

## 4. Install

In **Ubuntu**, in the `appsec-adjudicator` folder:

```bash
./scripts/install.sh
```

The script:
- checks for Python 3.11+, git and npm,
- creates a Python environment in `.venv` and installs the exact tested package versions,
- creates `.env` from `.env.example`,
- builds the dashboard.

It's safe to run again.

## 5. Configure

Settings go in `.env` in the `appsec-adjudicator` folder. To edit it:

```bash
nano .env      # save with Ctrl+O, Enter; exit with Ctrl+X
```

Fill in the providers you'll use. You need at least two models, ideally from different vendors.

| Provider | What to set |
|---|---|
| Claude API (Anthropic) | Run `ant auth login` in Ubuntu (a browser sign-in), or set `ANTHROPIC_API_KEY` |
| Claude on Amazon Bedrock | `AWS_REGION`, and `AWS_PROFILE` or the AWS access keys |
| Claude on Google Vertex AI | `GOOGLE_CLOUD_PROJECT`, then run `gcloud auth application-default login` |
| Claude on Microsoft Foundry | `ANTHROPIC_FOUNDRY_API_KEY` and `ANTHROPIC_FOUNDRY_RESOURCE` |
| OpenAI | `OPENAI_API_KEY` |
| Google Gemini | `GEMINI_API_KEY` |
| Any other vendor, a company gateway, your own API, or a local server | Nothing here: enter its base URL, and its key if it needs one, when you add the model in **Models**. The app saves the key to `.env` for you. |
| Private GitHub repositories | `GITHUB_TOKEN`, and `GITHUB_HOST` for GitHub Enterprise Server |
| Pull requests for fixes (optional) | `GITHUB_PR_TOKEN`, with Contents and Pull requests read and write access |

To try the app before you have credentials, set `ENABLE_MOCK_MODELS=1`: it adds two offline mock models that cost nothing.

Then keep the file private:

```bash
chmod 600 .env
```

`.env` is never committed to Git. Never paste a key into a file that is.

## 6. Start it

In **Ubuntu**:

```bash
cd ~/code/appsec-adjudicator
./scripts/start.sh
```

Then open http://localhost:5230 in your Windows browser. Keep the Ubuntu window open while you use the app, and stop it with Ctrl+C. The Ubuntu window lists which providers have credentials.

## 7. Check it works

1. Go to **Models**, add two models, and press **Test** on each. Each test sends one small, billed request.
2. Create a project. On **Setup**, write your false-positive definition, choose the champion and challenger, and add a repository.
3. On **Findings**, choose **Import findings** → **Add one finding**, describe a finding in that repository, then **Adjudicate new**.
4. Optionally, run the tests with `./scripts/test.sh`. All should pass: 105 backend and 9 dashboard. They use mock models and never spend credit.

## 8. Bring your projects from the Mac (optional)

1. On the Mac, stop the app (Ctrl+C). Copy the folder `~/code/appsec-adjudicator/data` to a USB drive or another approved transfer method. It contains cloned source code, so treat it as confidential.
2. On Windows, make sure the app isn't running.
3. In Explorer, copy the `data` folder into `\\wsl.localhost\Ubuntu\home\<your Linux user>\code\appsec-adjudicator\`.
4. In **Ubuntu**, run:

```bash
cd ~/code/appsec-adjudicator
chmod -R go-rwx data
```

Then start the app. Your models' settings come with the database, but not their keys: fill in `.env` on this computer.

## Company networks

- **WSL and VPNs:** if Ubuntu can't reach the internet, or http://localhost:5230 doesn't open in Windows, turn on WSL's mirrored networking. It makes WSL use Windows' own network connection.
  1. Create or edit `C:\Users\<you>\.wslconfig` with:

     ```ini
     [wsl2]
     networkingMode=mirrored
     ```

  2. In PowerShell, run `wsl --shutdown`, then reopen Ubuntu.
- **Certificate errors:** if `pip`, `npm`, `git` or model calls fail with errors such as "certificate verify failed" or "self-signed certificate in certificate chain", your network inspects TLS traffic. Ask IT for the company's root certificate as a `.crt` file. Then in **Ubuntu**:

  ```bash
  sudo cp /mnt/c/path/to/company-root.crt /usr/local/share/ca-certificates/
  sudo update-ca-certificates
  export PIP_CERT=/etc/ssl/certs/ca-certificates.crt
  export NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt
  export SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
  ./scripts/install.sh
  ```

  Put the `export SSL_CERT_FILE=...` line in `~/.bashrc` too, so the app's model calls trust the company certificate every time it starts.
- **Blocked AI providers:** if model tests fail with "Couldn't reach", the network may block the provider. Ask IT to allow it, or use a company-approved gateway: for OpenAI set `OPENAI_BASE_URL`, or add the gateway as an OpenAI-compatible model.

## Troubleshooting

| Problem | What to do |
|---|---|
| `wsl --install` fails or is blocked | Run PowerShell as administrator. If it's still blocked, ask IT to allow WSL. |
| `/usr/bin/env: 'bash\r': No such file or directory`, or `$'\r': command not found` | The code was cloned with Windows line endings. Delete the folder and clone again inside Ubuntu, as in step 3. |
| `python3 -m venv` fails | `sudo apt install python3-venv` |
| `node: command not found` after installing nvm | Close and reopen Ubuntu. |
| http://localhost:5230 doesn't open in Windows | Check the app is running in Ubuntu. If it is, turn on mirrored networking (above). |
| `address already in use` | Set a different `PORT` in `.env`. |
| `Unexpected host` | Open the app as `http://localhost:5230` or `http://127.0.0.1:5230`. |
| A model's **Test** says the credentials are missing or rejected | Check that provider's lines in `.env` (no `#` in front, no placeholder), then restart the app. |
| A repository shows **Failed** | For a private repository, set `GITHUB_TOKEN`. Check the URL and branch name. |
| The page says the dashboard isn't built | Run `./scripts/build.sh`, then restart. |

## Keeping it up to date

In **Ubuntu**:

```bash
cd ~/code/appsec-adjudicator
git pull
./scripts/install.sh   # picks up new packages and rebuilds the dashboard
```

Then restart the app.
