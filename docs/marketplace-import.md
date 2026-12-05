# Facebook Marketplace import

Click **Facebook Marketplace** in the top bar. Paste a listing link and the details you choose to copy, or import a UTF-8 CSV with columns `url,title,description,price,mileage,city,state`. Incomplete or suspicious listings stay in the review list rather than becoming ranked results.

**Auto-detect is optional.** In the Marketplace window, choose **Set up browser auto-detect → Save Browser Connector ZIP**. Extract the ZIP, then load the extracted folder from Developer mode in Chrome or Edge Extensions. In CarScout, choose **Enable and copy pairing code** and paste it into the connector. When you open an individual Marketplace listing, CarScout offers **Review Facebook listing**. It transfers the link only; you review and confirm any import yourself.

Browsing pages, page content, sign-in data, and private tabs are not imported. The app's normal search does not scan Facebook. You can turn the connector off at any time, or continue using paste without installing it.

The connector retries a failed local handoff up to three times at 30-second intervals. It checks the current active listing again before retrying, and does not store failed URLs. Browser content extraction remains manual.
