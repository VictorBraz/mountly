# Google sign-in (OAuth client)

Arch Drive needs your own Google OAuth client. This page explains why, how to create one, and what to expect afterwards.

## Why your own client

rclone ships a shared OAuth client, but it is rate-limited across all rclone users, and Arch Drive does not use it. You create a private client in your own Google Cloud project, so the quota is yours alone. The setup guide in the app walks through the same steps as below.

## Create the client

1. Open the Google Cloud Console and create a project (any name, for example "Arch Drive").
2. Enable the **Google Drive API** for that project (APIs & Services, Library).
3. Open **Google Auth Platform** and configure it:
   - Branding: app name and your email address.
   - Audience: choose **External**.
   - Test users: add your own Google account email.
   - Data access: add the scope `https://www.googleapis.com/auth/drive`.
4. Under Clients, create a client. Set the application type to **Desktop app**.
5. Download the client JSON (`client_secret_*.json`).
6. In Arch Drive, paste the client ID and secret, or import the JSON file. Only its contents are read; the file is not copied. A "Web application" client is rejected with a message asking for a Desktop app client.
7. Click Connect. Your browser opens Google's sign-in page and returns to a temporary page on `127.0.0.1` (loopback only).

## Testing mode and the 7-day limit

New projects start in **Testing** mode. For a restricted scope such as `drive`, Google expires refresh tokens after 7 days in Testing mode. After that, Arch Drive shows a "sign-in expired" notification and you must sign in again.

To avoid the weekly re-sign-in, set the publishing status to **In production**:

- Without verification, Google shows an "unverified app" warning screen at sign-in. Choose Advanced, then continue to the app.
- Unverified apps are capped at 100 users. This is fine for personal use.
- Full verification of a restricted scope requires a security review including a CASA assessment. It is not needed for personal use.

## Where secrets are stored

The client ID, client secret and token are stored in the login keyring (libsecret, attributes `app=arch-drive`). They are not written to `config.json`, `state.json`, rclone's config, the command line or the journal. Remove them with:

```bash
secret-tool clear app arch-drive
```

## Revoke access

Open your Google Account, then Security, then Third-party access, select the app and choose Remove access. To remove everything, also delete the Cloud project in the Cloud Console.
