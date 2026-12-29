# Cookie Jar Phone

An Android app that sends what [Flock You](https://github.com/MaxwellDPS/Flock-You-Android)
finds on a phone to [the upload receiver](../docs/receiver-upload.md) of The Cookie Jar,
without a tap. It scans nothing itself and has no permission to. Why it is built like this is in
[ADR-0090](../docs/architecture/decisions/0090-a-small-app-that-flock-you-feeds.md).

Status: a first version. It was tested on simulated Android 10 and 16 and on an emulator with
Android 14, each time with uploads to a real receiver, and not yet on a phone with Flock You.

## Setting it up

You need Android 10 or later, Flock You, and
[a receiver that is switched on](../docs/receiver-upload.md#before-the-first-upload).

1. On The Cookie Jar's page, open **Wardrive data**, **Upload nodes**. Type a name for the phone under
   **Register a node** and press **Register**. Its token appears above, once: copy it now. If it is
   lost, **Rotate token** beside the phone gives another, and the old one stops working.
2. Install this app and open it. Enter the receiver's address and the token.
3. Beside the token, press **Save the certificate**, and choose that file in this app. The app then
   trusts that one and no other, under whatever address the receiver has. If you gave the receiver
   a certificate from an authority of your own, choose that authority's (PEM). One from Let's
   Encrypt needs nothing here.
4. Switch on **Send what Flock You finds** and press **Save and test**. The app asks the
   receiver whether it knows this phone.
5. In Flock You's settings, open **Automation**, under **Alerts**.
   1. Switch on **Automation broadcasts**, the row that speaks of Tasker. Only then a new row appears
      below it: **Configure broadcast events**.
   2. Tap that row. It opens a list of switches. Leave them on.
   3. Scroll below them, past **Minimum threat level**, to the field **Only send to (package name)**.
      It shows `net.dinglisch.android.taskerm` as an example.
   4. Enter `io.github.infamousrusty.cookiejar.phone` and press **Save** beside it. The text above
      then says that broadcasts are sent only to this app.

   The name is needed: without it, Android does not pass the messages to this app, and other apps
   that are running can listen. The field is there since Flock You 0.0.5 (9 December 2026).
   For positions, **Include location** has to be on there as well.

Some makers' phones stop apps in the background. If findings arrive late, take this app out of
the battery saver in Android's settings.

An app that was never opened, or that was stopped in Android's settings, gets no messages until
it is opened again.

## What is sent

| Sent | Not sent |
| --- | --- |
| Kind, method, level and score, as Flock You names them | Flock You's descriptions, which can name a place or a person |
| Radio, signal strength, time | Notes, tracks and photos: Flock You does not pass them on |
| The address and name of the device or network, and its maker | Anything about the phone: neither its model nor its name |
| The position, **only if you switch it on**, to three decimals (about 100 metres) | Any position within 300 metres of home, if you enter where that is |

Flock You sends a message for a device that is new to it and for one that it now takes more
seriously, not each time it hears a known one again. With something odd on a radio, such as a
jammed satellite signal, one message in ten minutes is kept. Something odd and serious can arrive
twice: as the anomaly, and as the detection that Flock You makes of it.

In The Cookie Jar each finding is one observation, with the rule `builtin.another-detector`. It is
weak evidence, whatever level Flock You gave it.

## When there is no connection

Findings are encrypted and wait on the phone: for up to seven days, and up to 5,000 of them. What
was given up is counted on the app's page. They go out together, about a minute and a half after
the first one. After a failure the app waits a minute, then two, then four, up to an hour, or
as long as the receiver asks.

It stops and shows a notification when only you can put it right, for example when the token was
withdrawn, or when The Cookie Jar is too old to read findings (`receiver_too_old`). What is waiting stays.

## What it is safe against, and what not

- **Connections.** HTTPS only, no redirects. If the certificate cannot be checked, the token is not
  sent. A new address needs its token entered again.
- **What is on the phone.** The token, the findings and where home is are encrypted with a key in
  Android's keystore, and are in no backup. The address of the receiver is not encrypted.
- **Another app on the phone can send false findings.** Flock You's messages carry nothing that
  proves where they come from. So each part is checked, no more than 120 a minute are taken, and
  what arrives is weak evidence. An app that floods the queue can push real findings out.
- **A stolen phone.** Withdraw its token under **Upload nodes**. It can only send, never read.

## Building it

Java 17 or later and Android's SDK (`ANDROID_HOME`), nothing else. The app uses no library except
Kotlin's own.

```bash
cd phone
./gradlew :core:test :app:testDebugUnitTest :app:lintRelease :app:assembleRelease
./gradlew -PcoreOnly :core:test                 # without Android's SDK
python tools/test_with_receiver.py              # against a real receiver
python tools/test_with_receiver.py --phone      # on a phone or an emulator, about five minutes
```

`--phone` empties the app's queue and changes its settings, and removes the app from the phone
afterwards.

`core` holds all that needs no Android, so that it is tested quickly. The app takes it as source,
because Android's lint then finds calls that an older Android does not have.
[`phone_findings.v1.json`](../tests/fixtures/phone_findings.v1.json) is the contract: the app's
tests and the receiver's read the same table.

`targetSdk` is 36. From 37 on, Android asks the person before an app may reach the local network
(`ACCESS_LOCAL_NETWORK`), so raising it needs a change in the app.
