# What the app looks for

When a device uploads what it heard, or live data becomes an upload, the receiver looks at it
once more: does something stand out? What does is under **Wardrive data → Findings**. All of
it happens on your machine, after the upload is stored, and nothing is sent anywhere.

**A finding is a lead for you to judge, never proof.** Radios can lie: an address and a name
can be copied. No rule here says that something *is* malicious.

## The rules

| Rule | Looks for | Begins at |
|---|---|---|
| `wifi.open-twin` | An open network with the name of a protected one, heard within ten minutes and 500 metres of it | 35 % |
| `wifi.protection-lost` | A network with the same address and name that was protected before and is open now | 50 % |
| `wifi.many-names` | One access point with four names or more in one upload | 45 % |
| `wifi.flood` | 80 networks or more within a minute that were never heard before, most with made-up addresses | 60 % |
| `wifi.disconnects` | 30 frames or more within five minutes that tell devices to leave a network. Needs a sensor that takes down frames | 50 % |
| `bluetooth.tracker-along` | A tracker that is heard at three places or more, a kilometre apart, over 20 minutes. Needs a sensor that knows where it is | 45 % |
| `bluetooth.flood` | 150 Bluetooth devices or more within a minute that were never heard before and are all of one maker | 40 % |
| `report.camera`, `report.tool`, `report.radio`, `report.cellular`, `report.gnss`, `report.ultrasound` | What another program says that it recognised, such as Flock You on a phone | 30 %, at most 50 % |

The last ones are another program's word. Such a program sends its conclusion and not what it
measured, so the app cannot check it, and says so.

## What a finding says

These are six different things, and the app never makes one figure of them.

| | |
|---|---|
| Severity | How much it matters if it is true |
| How sure | How likely it is true, from this evidence alone: 5 % to 95 %, never certain. The page shows where the rule begins and what each reason adds or takes away |
| Evidence | What it rests on: *another program's word*, *a list from a scan*, or *single frames* |
| Possible harm | What it could lead to |
| How often | Sightings, uploads, the first and the last time |
| Heard by | How many senders heard it. Two that heard the same are worth more than one |

Below that are what was seen, the observations it is made from, **what else it could be**, and
**what this evidence cannot tell**.

The same thing in several uploads is one finding. It goes when the last upload that speaks for
it is deleted.

## What you make of it

| Status | What it does |
|---|---|
| New | Nobody has looked at it |
| Seen | It stays in the list |
| Being worked on | It stays in the list, and **its uploads are not deleted by age** until the status is another one, at most 200 of them |
| Dismissed | It leaves the list, and is new again if it goes on |
| False alarm | It stays out of the list, also if it goes on |
| Trusted | The same, for what is yours or known. It is only about this finding: the app trusts nothing else that this device does |

Notes hold 2,000 characters and stay as long as the finding. Who set a status or wrote a note
is in the receiver's audit log, without the text. *False alarm* and *Trusted* are kept after
the finding is gone, as a digest of the rule and what it was about, so that it does not come
back as new. That is in `finding_decisions.json`, which is in a backup of the app. If the file
cannot be read, the page says so, nothing can be decided, and uploads are deleted by age as
all others.

## In Home Assistant

How many findings are open, and how many of those are of high severity, are two sensors of the
receiver's device. With the option `receiver_home_assistant_details` each new finding is an event
as well, which an automation can act on: [the messages and an
example](mqtt-topics.md#senders-and-new-findings-opt-in).

## When an update brings other rules

Then all uploads that are still there are looked at again, the oldest first, and the page says
how many are left. What you decided stays.

A module that fails on an upload costs its own findings there and nothing else. **What is
looked for**, at the end of the page, shows how each does.

## How good are they?

That is not measured yet. Each rule was tested with made-up data: what it is for, and ordinary
things that look alike, such as a chain of shops with one name, a crowd at a station, or a
tracker that lies at home. How often a rule is right on a real street needs recordings where
somebody knows what was there. Until then, take the figures as a scale of this app and not as
odds.
