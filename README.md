# Personal number bot (single user)
Personal Telegram bot to get a temporary number and read its code. Locked to one Telegram ID.
Free numbers are PUBLIC and shared: anyone can read the codes, and WhatsApp/Telegram/others often reject them. Do not use them for banks, payments, crypto, government or age-verified services, or for fake/bulk accounts (source terms: https://getvirtualphonenumber.com/terms).
No token is stored in this repo. Set BOT_TOKEN as an environment variable on the host.

## Number list (single user)
- ➕ Add numbers: paste a list (one per line) or send a .txt file. Stored for you only.
- 🌐 Free numbers: pulls public numbers into your list from OnlineSim's official free API (https://onlinesim.io/openapi_docs/Onlinesim-API-UN/Onlinesim-API-UN-get-api-getfreelist/) or getvirtualphonenumber.com (https://getvirtualphonenumber.com/api). No scraping, no keys.
- 📋 My numbers: tap a number to see its recent SMS (for numbers from those two sources). Numbers you pasted yourself can't show SMS.
- Honest limits: these numbers are public and shared, anyone can read their SMS, and WhatsApp/Telegram/Google often reject them. Both sources ban banks, payments, crypto, government and age-ID services, and fake or bulk accounts.
- On Render free the list file is erased on restart or redeploy. Keep your own copy.

## Auto refresh (every 30 minutes)
When you use the bot and the last refresh is older than 30 minutes (or after a restart), it replaces the numbers it fetched itself with fresh ones from the two official free APIs (up to 10 per country). Numbers you added by hand are kept. No scraping, no keys. Change the interval with REFRESH_MINUTES.
