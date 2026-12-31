# Lead Agent

No API keys and no paid services. You only install Python; the first start adds two free packages (pyarrow and certifi).

## Start
1. Install Python 3 from https://www.python.org/downloads/. On Windows, tick "Add Python to PATH".
2. Unzip this folder.
3. Windows: double-click `start-windows.bat`. Mac: open Terminal in this folder and run `sh start-mac-linux.command`.
4. Your browser opens http://127.0.0.1:8765 (or the next number if that one is in use). The version is shown next to the name. Use Chrome or Edge, and sign in to WhatsApp Web in the same browser.

## Use
1. In Setup, enter your name, company, message, business types and areas. Press Save.
2. Press Start agent. It goes through the areas from top to bottom, reads each website and saves the leads.
3. Open a lead. Check the website and Google Maps profile, then edit the message or flyer headline.
4. Press "Copy flyer and open WhatsApp". Paste the flyer with Ctrl+V (Cmd+V on Mac) and press Send.
5. Come back and press "Yes, sent". After 3 days with no reply, the lead shows under "Follow-up due" once.

## Good to know
- Many US business numbers are landlines and are not on WhatsApp. Mark them "Not on WhatsApp" and call instead.
- WhatsApp bans numbers for bulk or automated messages, and people can report unwanted ones. Keep volume low,
  write to each business personally, and calling first to ask permission is safer. US marketing rules also apply.
- "No website found in business data" does not prove there is no website. Check the Google Maps profile first.
- Leads are stored in `leads.db` in this folder, on your computer only.
- Business data: Overture Maps Foundation, https://overturemaps.org (terms: https://docs.overturemaps.org/attribution/).
  City search: (c) OpenStreetMap contributors, https://www.openstreetmap.org/copyright
