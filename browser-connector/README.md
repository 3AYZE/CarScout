# CarScout Marketplace Link Assist (Chrome and Edge)

1. Extract this connector ZIP into a folder you can keep.
2. In Chrome, open `chrome://extensions`; in Edge, open `edge://extensions`. Turn on **Developer mode**, select **Load unpacked**, and choose the folder containing `manifest.json`.
3. In CarScout, use **Facebook Marketplace → Set up browser auto-detect → Enable and copy pairing code**.
4. Open the extension from the browser's Extensions menu, paste the code and select **Connect**. Approve Facebook tab access if you want links detected.
5. With CarScout running, open one Marketplace listing in an active browser tab. Click **Review Facebook listing** in CarScout to use the detected URL. Copy the listing text and review it as usual. Browsing pages, non-Facebook tabs and private windows are ignored. Other products with the same individual listing URL format can produce a suggestion, but still have to pass vehicle validation.

The connector does not read page content, cookies, Facebook accounts, or browsing history. It sends only a canonical Marketplace item URL to CarScout on the same computer. It never auto-imports. The pairing code stays on this computer. Use **Disconnect** in the extension or **Turn off** in CarScout to stop it. Turning off CarScout's receiver rotates the code on the next setup.

More help: [Chrome: Load an unpacked extension](https://developer.chrome.com/docs/extensions/get-started/tutorial/hello-world) · [Edge: Load an unpacked extension](https://learn.microsoft.com/en-us/microsoft-edge/extensions-chromium/getting-started/part1-simple-extension)

The extension popup shows whether CarScout is reachable and offers **Send current listing** if you want to retry manually. In CarScout, **Dismiss** removes a detected link without touching your draft.

If CarScout is unavailable, the connector retries at 30-second intervals up to three times, only checking the currently active individual listing. It never stores a failed listing URL. Disconnecting cancels scheduled retries; you can also retry manually from the popup.
