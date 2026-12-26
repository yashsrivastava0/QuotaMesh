# Your other devices

Keep the same keys on your Windows laptop, your Mac and your phone. Everything is on the
**Devices** page. Nothing here uses an account or a server of ours, and all of it is off until you
turn it on.

| You want to | Use | Needs |
| --- | --- | --- |
| Keep two computers the same, by themselves | **Connect a computer** | QuotaMesh on both, the same network |
| Send keys once, or without a shared network | **A share file** over AirDrop, Bluetooth, a USB stick or anything else | QuotaMesh on both |
| Get a key onto an iPhone or Android phone, or send one back | **The QR code** | The same Wi-Fi. No app |

## Connect two computers

1. On both computers open **Devices** and press **Connect a computer**.
2. On either one, press the name of the other.
3. Both show the same six digits. Press **They match** on both.

If the digits differ, press **They differ**: something else on the network answered.

If the computers do not find each other, open **They don't find each other?** in the same window. It
shows a code and an address to type on the other computer.

From then on they compare keys whenever both are running on the same network: soon after a change,
and about once a minute. When one is away it catches up later.

The window stays open for ten minutes. A code works once, and five wrong tries close it. Pair only
your own computers:
**all saved keys, passwords included, are copied both ways.** Removing a computer stops the
comparing. The keys it already has stay there, so replace them at the service if you lost it.

If they do not find each other:

- **Windows** asks once whether QuotaMesh may use the network. Allow it on *private* networks, and
  check that your Wi-Fi is set to *Private*.
- **macOS 15 and later** asks whether QuotaMesh may find devices on your local network. Allow it, or
  turn it on later in System Settings, Privacy & Security, Local Network.
- Guest and office Wi-Fi often keeps devices apart. Use a phone hotspot or a share file.

## A share file

**Make a share file** asks for a passphrase and gives you one encrypted `.qms` file. Send it however
you like:

- **AirDrop:** press **Send…** in Safari, or right-click the file in Finder and choose Share.
- **Bluetooth or nearby sharing on Windows:** press **Send…**, or right-click the file and choose
  Share.
- A USB stick, a cloud drive, a message: the file is unreadable without the passphrase. Send that
  another way.

The Mac app has **Send with AirDrop** right after saving, and the Windows app **Show in folder**.

On the other computer double-click the file, if QuotaMesh is installed as an app there. Otherwise press
**Open a share file**, or drop the file on the dashboard. Opening one adds and updates keys, and never
removes any. The command line has the same: `quotamesh share FILE` and `quotamesh receive FILE`.

Some browsers can only send the file with a `.txt` name. It is the same file.

## Your phone

Press **Show QR code** and point the phone's camera at it. The page lists your keys, copies one when
you tap it, and can send a key to the computer. It closes after ten minutes or when you press Stop.

Safari warns once that the connection is not private. That is expected: your computer made its own
certificate, because no public authority can vouch for a computer at home. Tap **Show Details**, then
**visit this website**. Do this on your own Wi-Fi, not in a café: on a network you do not trust,
somebody could answer in your computer's place and the warning would look the same.

**To scan only once,** press **Keep this phone connected** on the phone's page and bookmark the page.
If you add it to the Home Screen and iOS offers **Open as Web App**, turn that off: a web app keeps its own
data, apart from Safari, and may ask for a new code.
It then opens whenever this computer runs QuotaMesh with sharing on and the phone is on the same
network. Anyone who can unlock the phone can copy the keys there, so do this only on your own phone.
Remove it on the Devices page at any time. A phone that is not used for 90 days is removed by itself. If
the router gives the computer another address, scan a new code.

The certificate warning can come back when you open the bookmark. Go on only on your own Wi-Fi. Anywhere
else, close the page: whoever answers there would get this phone's access to your keys. If you did go
on, remove the phone on the Devices page and scan a new code at home.

The phone does not keep a synced copy. That would need an app from the App Store.

## What is kept the same

- **Shared:** keys and passwords with their name, service, owner, username, note, and whether they
  are turned on or free.
- **Not shared:** projects and folders, because paths differ per computer; usage, credit you typed
  in and limits, because each computer counts its own; and settings. Each computer checks a key it
  receives by itself.
- The latest change wins, separately for the name, owner, username, note and so on. Clearing one is a
  change too. A detail nobody changed is filled in from the other side.
- Two different keys with one name both stay. One becomes "Claude (2)", on every computer the same one.
- Removing a key removes it from paired computers too, unless a connected project there still
  depends on it. What you removed before pairing is left alone on both sides.
- Times come from each computer's clock. A clock that is minutes off can make the older of two close
  changes win, so leave both on automatic time.

## How it is protected

- The dashboard and the proxy still answer only on `127.0.0.1`. Sharing uses a second, separate
  listener on port 8790 that knows nothing but pairing, comparing keys and the phone page. It is off
  by default, refuses addresses outside private networks, and limits how many connections are open, so
  idle ones cannot tie up the dashboard.
- Everything on it is encrypted with TLS. Each computer has its own certificate. Pairing stores the
  other one's exact certificate, so nobody else on the network can take its place afterwards.
- The six digits are made from both certificates and from random numbers that neither side can choose
  after seeing the other's. Somebody in the middle ends up with different digits on the two screens,
  except by a chance of one in a million per try, and there are five tries at most. Nothing is saved
  before both sides confirm.
- The typed code proves both certificates to each other as well. Somebody in the middle cannot pass
  the proof on, because it covers the certificate each side really sees.
- After pairing, a random token per pair is needed as well. It and the certificate's private key are
  stored encrypted.
- Computers find each other with a small broadcast that holds a random number and a port, plus the
  computer's name while a code is shown. It is only a hint about the address, never proof.
- A share file uses the same encryption as the recovery file: AES-256-GCM, with a key made from your
  passphrase by scrypt.
