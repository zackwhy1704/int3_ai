# int3 local mode — partner notes (pilot preview)

In local mode the assistant runs **on your own PC**, inside the official Hermes app. Your company brain
and your assistant's memory stay on int3's server. Install the **int3** app, let it get Hermes for you if
needed, sign in with your invite, and click **Launch Hermes**. int3 sets Hermes up for you each time.

## Before you install: check Smart App Control

1. Open **Windows Security** (press the Windows key and type `Windows Security`).
2. Click **App & browser control**, then **Smart App Control settings**.
3. What it says decides what happens next:
   - **On**: stop here and tell us. Windows blocks the int3 installer, and gives you no "Run anyway"
     option, until we ship a code-signed version. Please don't switch Smart App Control off just for
     int3; Windows may not let you switch it back on.
   - **Evaluation** or **Off**: carry on. Windows will probably show **"Windows protected your PC"**
     when you open the int3 installer, because this early version isn't code-signed yet. Click
     **More info**, check it says *int3_…_x64-setup.exe*, then click **Run anyway**.

If a message says **Smart App Control blocked** int3 (now or later, for example after Windows switches
Evaluation to On), there is no way past it. Tell us.

## Install int3

1. Go to the [int3 download page](https://github.com/zackwhy1704/int3_ai/releases/latest). It always shows
   the newest version.
2. Under **Assets**, click the installer, `int3_<version>_x64-setup.exe` (for example `int3_0.2.2_x64-setup.exe`).
3. Open it (see the Smart App Control step above). It installs for your Windows account only and shouldn't
   ask for an administrator password.

**Already have int3 0.2.0?** Install the latest version once by hand as above, over the top: your sign-in
and settings stay. 0.2.0 can't update itself; from 0.2.1 on, int3 does.

### Updates

int3 checks for a newer version when it starts and each time you click **Launch Hermes**. If there is one, a
bar at the top says so: click **Update int3**. int3 closes, a small installer window runs, and int3 opens
again on the new version. If int3 ever says a check needs a newer int3, the same **Update int3** button
appears next to that message. If an update can't be installed, int3 says so and the version you have
keeps working.

## Signing in

There are two ways to sign in. Your company decides which ones are switched on. **During the pilot, use
the invite link we send you.** Sign-in with your work email will be switched on for your company later,
and we'll tell you when.

**With an invite link**

1. If int3 shows **Work email**, click **Have an invite link?** underneath it.
2. Paste the whole link we sent you and continue.

An invite link works once and expires after 7 days. If yours has expired, ask us for a new one.

**With your work email (once it's switched on for your company)**

1. Type your work email and click **Send code**.
2. Within a minute you get an email titled **Your int3 sign-in code**. Type the 6 digits into int3.
   Pasting is fine, and spaces don't matter.
3. You're signed in.

Good to know about codes:
- A code works for 10 minutes and only in the int3 window that asked for it.
- After 5 wrong tries the code stops working. Click **Send a new code** to get another.
- **Send a new code** is greyed out for a minute after each code. Only the newest code works.
- **Use a different email** takes you back if you mistyped your address.
- int3 shows the same screen for any email you type. If the email isn't an int3 account at your company,
  no code arrives. Check the address, then ask your int3 admin.
- **Never give the code to anyone.** int3 staff will never ask for it. If you get a code you didn't ask
  for, ignore it.

**If no code arrives**
- Wait a minute.
- Check your Junk or Quarantine folder.
- Check the address you typed.
- If codes never arrive, your company's mail filter may be holding them. Tell us and we'll work it out
  with your IT team.
- After several codes have been used up with wrong tries, your email is paused from signing in for a
  day, and no more codes arrive. Tell us and we can lift it.

**Messages you might see**
- "Too many attempts from this network. Try again in an hour." Many sign-ins came from your office
  network in a short time. Wait an hour.
- "You're already signed in on 5 devices…" Sign out an old PC first: on any signed-in PC, go to
  **Account**, then **Signed-in devices**.

**A PC that has never signed in to int3** asks for an invite link the first time: "This PC doesn't know
your int3 server yet." After that, it remembers your company's server, even after you sign out.

**Switching person or leaving.** **Switch user** signs this PC out and goes back to the sign-in screen. When
someone leaves, the company admin asks us to deactivate them. Their PCs are signed out at once and new codes
stop.

## Getting Hermes (int3 does this with you)

You don't need to install Hermes first. Open **int3**: if Hermes isn't on this PC yet, int3 shows **Get
Hermes** instead of the sign-in screen.

1. Click **Install Hermes (free, Microsoft Store)**. int3 installs Hermes Agent (publisher **Nous Research
   Inc.**) from the Microsoft Store for you, in the background: no Store window, no Microsoft account and
   nothing to accept. The line under the button shows what it is doing and for how long.
2. Wait: allow ~20 minutes for the first Hermes download (2.8 GB). You can keep working meanwhile. If int3
   says **Still installing in the background**, that's normal on a first install: leave int3 open and it
   carries on by itself.
3. int3 moves on to **Sign in** by itself once Hermes is installed. You don't need to open Hermes or set
   anything up in it.

If int3 can't install Hermes by itself, it opens the Microsoft Store on Hermes Agent instead and says so.
Click **Get** or **Install** there; int3 still moves on by itself when it's done. You can also choose
**Open the Microsoft Store instead** yourself.

The first time Hermes opens, it may ask you to pick an AI provider. That's the same choice as **Choose AI
model** below.

**Store blocked on your PC?** (some company PCs turn the Store off) Click that link in int3. Your browser
opens Nous's download page instead. int3 is tested with the Microsoft Store version of Hermes only; the
other version is untested, so tell us if you have to use it.

The Store keeps Hermes up to date by itself. When it moves to a version we haven't tested yet, int3 says so
on the Library screen and still lets you launch; the company brain keeps checking Hermes's setup either way.

## Choosing the AI model

Click **Choose AI model** in int3. It opens Hermes's Providers screen. Use one of these:

- an API key;
- a model running on this PC;
- a sign-in you complete in that screen.

int3 does **not** let Hermes reuse a login it finds on the PC, such as a personal Claude Code or ChatGPT
(Codex) sign-in, unless your company has allowed it. If Hermes picks one up, int3 stops the company brain
and tells you to choose another model.

### A model running on this PC (experimental in the pilot)

You can run the AI model on your own PC (for example with Ollama), so your questions and the company
passages never go to an AI provider. In the pilot this is **experimental**, and it needs a PC with a
capable graphics card (GPU):

- **It is slow without a GPU.** We measured qwen3:4b on an office PC without a usable GPU (Intel Core
  i3-10100T, 16 GB): one question took **71 minutes**. A smaller model (qwen3:1.7b) was faster but couldn't
  use the company brain's tools reliably.
- **Answers are checked differently.** A cloud model gets help from int3 to cite its sources; a model on
  your PC is asked to check its own citations, and int3 records any answer where it didn't.
- **int3 keeps Hermes from reaching cloud models.** It points all of Hermes's background AI tasks at your
  model, turns off fallback models and the background model-list and update downloads Hermes lets us switch
  off, and stops the company brain if Hermes holds any cloud AI key or sign-in, even one you added later.
- **Some downloads can't be switched off:** Hermes still fetches its plugin list and a public list of model
  facts (models.dev), and Ollama contacts ollama.com when it starts. These carry no questions, answers or
  company data.

## What the assistant can see on this PC

- **It can save files only in your int3 workspace** (`int3-workspace` in your user folder). That folder
  must not be inside OneDrive, Dropbox, Google Drive, iCloud Drive or Box, or int3 refuses it.
- **It can read files anywhere you can.** Reading is not limited to the workspace. When the assistant
  opens a file, its contents go to the AI model you chose, as with any AI assistant. Only point it at
  files you'd be happy to send to that AI provider. A model running on this PC keeps them on this PC.

## Saving company knowledge: the confirmation card

When you ask the assistant to save something **for the company**, Hermes shows a card that names the
scope it will go into (for example "Company-wide" or "Operations").

- Right scope: choose **Yes**, then **Confirm and continue**. The scope's owner then approves it.
- **Wrong scope: choose No**, then tell the assistant which scope to use. **Don't use "Other"**: anything
  typed under Other is discarded, and nothing is saved.

## Forwarding email to the company brain

Your int3 admin can give your team a forwarding address. Forward an email to it, and int3 suggests the facts
in that email for the company brain. Nothing is saved until the scope's owner approves it in the **Review**
tab in int3.

- **Forward from your company email address only.** int3 accepts a forward only when it comes from the
  company address you were invited with and your company's mail server vouches for it. If you forward from a
  personal address (for example Gmail), the email is dropped without being read and nothing is saved.
- **Quarantine.** Before anything else happens, int3 checks each email for sensitive information, such as
  NRIC/FIN numbers, card numbers, passwords, pay, HR or medical details, and lists of personal data. If the
  email has any, int3 quarantines it:
  - its text is not kept and is never sent to an AI model;
  - only the kind of information is recorded, never the content;
  - a quarantined email is never released.

  If the AI spots sensitive information that these checks missed, int3 quarantines the email in the same
  way. To save a fact from a quarantined email, tell the assistant the fact yourself, without the sensitive part.
- **int3's AI processes forwarded emails.** int3 sends the text of forwarded emails to int3's cloud AI
  provider to find the facts, whatever AI model you chose for your own chats, even a model running on this
  PC. int3 deletes the email text after 14 days.

## Don't use Hermes Cloud backup

Don't use **Move to Hermes Cloud** in Hermes (Settings › Backup & Transfer). It copies your whole Hermes
setup to Nous's cloud, including your int3 sign-in and your chats, which contain company answers. If int3
sees Hermes connected to a Hermes Cloud agent, it **signs you out** on this PC straight away and tells you
why. Remove that connection in Hermes, then ask your int3 admin for a new invite to sign in again. A plain
**Backup** file saved on this PC also contains your int3 sign-in, so don't share it.

## Memory

When you ask the assistant to "remember" something, it is saved on int3's server, not on this PC. Only
you can see it. Open **Memory** in int3 to see everything saved, delete one item, or delete everything.
Deleting is permanent. The assistant only saves what you ask it to remember; it never uploads whole
conversations. If your company stops using int3, all memories are deleted 30 days later.

## Things that look odd but are expected

- Hermes may show a **"Share with Nous"** usage-data question on first start. int3 answers it "no" in
  advance, so normally you won't see it. If you do, choose **No thanks**: int3 stops the company brain
  while usage sharing is on.
- If you change Hermes settings that int3 manages (tools, approvals, memory, the int3 connection), the
  company brain stops within about 15 seconds and int3 says why. Click **Launch Hermes** again to put
  them back.
- About once a day the connection expires. Hermes then says to reopen int3. Click **Launch Hermes**.
- If int3 says it **couldn't stop Hermes's background process**, Hermes is still working on something. Wait
  for it to finish (or quit Hermes), then click **Launch Hermes** again. Nothing was changed.
