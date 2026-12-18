# Facebook Marketplace import

Click **Facebook Marketplace** in the top bar. Paste a listing link and the details you choose to copy, import a UTF-8 CSV with columns `url,title,description,price,mileage,city,state`, or let the optional browser connector fill the form from the open listing. Incomplete or suspicious listings stay in the review list rather than becoming ranked results.

**Auto-detect is optional.** In the Marketplace window, choose **Set up browser auto-detect → Save Browser Connector ZIP**. Extract the ZIP, then load the extracted folder from Developer mode in Chrome or Edge Extensions. In CarScout, choose **Enable and copy pairing code** and paste it into the connector. When you open an individual Marketplace listing, the connector reads the visible details of that listing tab (title, price, mileage, location and description) and CarScout opens the import form with those details; you review and confirm any import yourself with **Add listing**. If the details cannot be read, or an unsaved draft for another listing is open, CarScout offers **Review Facebook listing** instead of replacing the form.

Browsing pages, other tabs, sign-in data, and private tabs are not imported. The connector reads only the active individual listing page while Facebook tab access is granted. The app's normal search does not scan Facebook. You can turn the connector off at any time, or continue using paste without installing it.

The connector retries a failed local handoff up to three times at 30-second intervals. It checks the current active listing again before retrying, and does not store failed URLs. If page details cannot be read, use **Paste listing** to fill the form manually.
