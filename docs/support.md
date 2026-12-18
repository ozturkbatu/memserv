# Marketitive support, and break-glass recovery

Two ways Marketitive (or, on your own instance, whoever runs `memserv` for you) can help when you are stuck. Both create
or reset an ordinary admin account — never a special or hidden one. It shows up in `memserv admin`'s people list and in
the token file exactly like any other admin, and you can reset its passphrase or remove it yourself at any time.

## The support account (offered during `memserv init`)

Right after your first admin is created, `memserv init` asks whether to also create a **Marketitive Support** admin
account (`support@marketitive.com`) with its own freshly generated passphrase. This is opt-in: type `yes`, or press
enter to skip it.

If you say yes, the passphrase is printed once, on your screen, and sent nowhere by memserv itself. It is yours to keep.
If you later want our help, email `support@marketitive.com` and share it when asked; we sign in with it like any admin.
Until you do that, nobody at Marketitive has access through this account.

You are always in control of it: reset its passphrase or remove it in `memserv admin` (people list, options `r`/`x`) at
any time, including right after we have helped you.

## Break-glass recovery (`memserv rescue`)

If every admin on an instance has forgotten their passphrase, or the one admin is gone, there is no way to fix that over
the network — signing in needs a passphrase, and nobody has one. The only way in at that point is shell access to the
machine the instance runs on. With `memserv`'s environment loaded for that instance:

```
memserv rescue --email support@marketitive.com
```

This asks for a `yes`, then creates (or, if it already exists, resets) one ordinary admin account and prints its
passphrase once. It is never reachable over the network and asks no passphrase of its own — shell access to the machine
is the only thing that lets anyone run it. Every use is written to that instance's own audit log with the local machine
user and host that ran it, so it is visible afterward to anyone who looks.

If Marketitive runs this for you during a support call, we will tell you we did it and why, and ask whether to keep the
account as standing support access or remove it once you are back in.
