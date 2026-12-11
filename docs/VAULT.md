# The shared vault

The vault is one private library for every clip you and your friends make. Each of you makes clips
on your own computer with your own OpenAI key. ClipForge uploads every finished clip to the vault
by itself. On any phone or computer, all of you can then watch the clips, save them, copy the
caption and hashtags, and log where each one was posted. That way nobody posts the same clip twice.

```
 your Mac (your OpenAI key) ──┐
 friend 1 (their own key)  ───┼──>  the vault on Render  <──  everyone's phones
 friend 2 (their own key)  ───┘     (videos + who posted what)
```

- Nobody shares an OpenAI key. Each ClipForge uses the key in its own `.env`, and the vault
  never sees it.
- Everyone has their own vault key too, so the owner can remove one person without changing
  anyone else's.
- The vault is private: every page and every video needs a sign-in.

**Cost:** about $9.50 a month on Render. That's the smallest paid plan ($7) plus a 10 GB disk
($2.50), which holds about 400 clips. The disk can be made bigger later but never smaller. Prices
are from Render's pricing page in December 2026; check render.com/pricing for current ones.

The owner (whoever pays for Render) does steps 1–3 once. Everyone does step 4.

## 1. Put ClipForge on GitHub (owner, once)

Render builds the vault from a GitHub repository, and your friends download ClipForge from the
same place.

1. Install [GitHub Desktop](https://desktop.github.com) and sign in (or create a free GitHub
   account).
2. **File → Add Local Repository →** choose the `AI clipper` folder.
3. Check the list of changed files: `.env` and `data/` must **not** be in it. They're excluded on
   purpose, because `.env` holds your OpenAI key and `data/` holds your videos.
4. Write a summary such as "ClipForge" and press **Commit to main**.
5. Press **Publish repository** and keep **Keep this code private** ticked.
6. On github.com, open the repository, go to **Settings → Collaborators**, and add your two
   friends by their GitHub usernames.

## 2. Create the vault on Render (owner, once)

1. Sign up at [render.com](https://render.com) and connect your GitHub account.
2. Choose **New → Blueprint** and pick the ClipForge repository. Render reads `render.yaml` and
   shows one web service, `clipforge-vault`, with a 10 GB disk.
3. It asks for **VAULT_OWNER_NAME**: type your name as your friends should see it.
4. Press **Apply**, then add a payment method if asked (disks need a paid plan).
5. Wait until the service shows **Live**, which takes a few minutes. The vault's address is at the
   top of the page, something like `https://clipforge-vault.onrender.com`.
6. Your key is under **Environment → VAULT_OWNER_KEY**. Render made it randomly; click to reveal
   it and copy it. Treat it like a password.

## 3. Sign in and invite your friends (owner, once)

1. Open the vault's address on your phone and sign in with your owner key. On iPhone,
   **Share → Add to Home Screen** makes it an app.
2. Go to **Team → Add a friend**, type their name and press **Add**.
3. Send them the **invite link** in a private message. Opening it signs them in on their phone
   and shows them their key. The key is shown only once; if it's lost, press **New key** next to
   their name.

## 4. Connect ClipForge (everyone)

On each computer, open the ClipForge dashboard and go to **Vault**. Paste the vault's address and
your own vault key, then press **Connect**.

That's it. From now on, every clip that ClipForge finishes uploads by itself, best first. The
Vault page shows what's uploading, what's waiting and anything that failed.

### Your friends' first install

Your friends need ClipForge on their own computers first. It works best on a Mac with Apple Silicon:

1. In GitHub Desktop: **File → Clone Repository →** the ClipForge repository.
2. Follow **Setup (macOS, Apple Silicon)** in the README: Homebrew, ffmpeg, uv, and Node
   (`brew install node`, needed for the dashboard). Then run `make setup` in the ClipForge folder,
   and check that `make doctor` says ok.
3. Put **their own** OpenAI key in their `.env`: `OPENAI_API_KEY=sk-...`
4. Start it with `npm run dev`, open http://127.0.0.1:5173, and do step 4 above.

## Day to day

- **Make clips as usual.** Clips you reject before they upload stay on your computer. Approved
  clips show in the vault as **Ready to post**, and clips you haven't reviewed yet show under
  **To review**. A clip's status only changes in the ClipForge that made it.
- **Post from your phone.** Open a clip, then press **Save or share video** and tap again. On a
  phone that opens the share sheet, so you can save the video to Photos or send it straight to
  TikTok or Instagram. Copy the caption, post, then press **I posted this** and paste the post's
  link.
- **Don't double-post.** The vault warns you if a friend already posted that clip on the same
  app. The same clip from two accounts usually gets flagged as a duplicate and isn't paid.
- **Campaigns pay each person separately.** Join a campaign on the marketplace with your own
  account before posting a clip for it.
- **Earnings:** posts you log in ClipForge's Analytics show up in the vault with their views. A
  post you log in the vault on your own clip comes back to your ClipForge, so the coach learns
  from it.
- **Space:** the vault's Team page shows how full the disk is. Delete old clips from the vault
  (each clip has a **Delete** button at the bottom), or make the disk bigger in Render under
  **Disks**. A clip deleted from the vault stays on the computer that made it, and isn't
  uploaded again unless someone presses **Put it back** on it in Review.

## Trying it on one computer first

`uv run clipforge vault serve` starts a vault at http://127.0.0.1:8100. It's only reachable from
this computer, so it's for trying things out. Your owner key is saved in
`data/vault-server/owner.key`. Connect ClipForge to `http://127.0.0.1:8100` with that key.

Other commands: `uv run clipforge vault status` shows what has been sent, and
`uv run clipforge vault push` sends everything that's waiting right away.

## When something goes wrong

| What you see | What to do |
| --- | --- |
| "Can't reach the vault" | Open the vault's address in a browser. If it doesn't load, check the service in Render; it may be redeploying (a few seconds). Uploads retry by themselves. |
| "The vault didn't accept your key" | Copy the key again. The owner can press **New key** for anyone on the Team page. The owner's own key is VAULT_OWNER_KEY in Render. |
| "The vault's disk is full" | Delete old clips in the vault, or raise the disk size in Render (**Disks**). |
| A clip shows "vault problem" in Review | The Vault page says why. Press **Try again** there. |
| A friend lost their phone | On the Team page, press **New key** (or **Remove**) next to their name. Their old key and sign-ins stop working at once. |

## How it's built

- **Server:** `src/clipforge/vault/server.py` is a small FastAPI app with SQLite and files on
  Render's disk. Its only requirements are in `deploy/vault/requirements.txt`, and `render.yaml`
  describes the whole service. Pushing to GitHub redeploys it.
- **Web page:** `src/clipforge/vault/static/` is plain HTML, CSS and JavaScript with no build step.
- **ClipForge side:** `src/clipforge/vault/sync.py` uploads clips and keeps their status, post
  text and posts in step. `src/clipforge/vault/client.py` talks to the server.
- **Security:**
  - Only a SHA-256 of each key is stored.
  - Every write needs an `X-Vault` header, which other websites can't make your browser send.
  - Sign-in cookies are HttpOnly and https-only.
  - Uploads are checked against their SHA-256 and file type, and the page shows everything as
    plain text.
