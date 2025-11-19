import os, asyncio, logging
from datetime import datetime, timezone, timedelta
import redis.asyncio as aioredis
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters

logging.basicConfig(level=logging.INFO)

# Read env vars
BOTS_RAW = os.getenv("BOTS", "")           # bot1=TOKEN,bot2=TOKEN
ADMIN_IDS_RAW = os.getenv("ADMIN_IDS", "") # comma-separated
REDIS_URL = os.getenv("REDIS_URL")         # provided by Railway

if not REDIS_URL:
    raise SystemExit("❌ REDIS_URL not set")

# Parse BOT list
def parse_bots(s: str):
    out = {}
    for p in [x.strip() for x in s.split(",") if x.strip()]:
        if "=" in p:
            k, v = p.split("=", 1)
            out[k.strip()] = v.strip()
    return out

BOTS = parse_bots(BOTS_RAW)
ADMIN_IDS = {int(x) for x in ADMIN_IDS_RAW.split(",") if x.strip().isdigit()}

# Redis client
redis = aioredis.from_url(REDIS_URL, decode_responses=True)

# Utilities
def today_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")

async def redis_incr(key, amount=1):
    try:
        await redis.incrby(key, amount)
    except:
        pass

async def redis_int(key):
    v = await redis.get(key)
    return int(v) if v and v.isdigit() else 0

async def get_user(bot, uid):
    return await redis.hgetall(f"user:{bot}:{uid}") or {}

async def save_user(bot, uid, data):
    await redis.hset(f"user:{bot}:{uid}", mapping=data)

async def list_user_keys(bot):
    keys = []
    cursor = 0
    while True:
        cursor, part = await redis.scan(cursor, match=f"user:{bot}:*")
        keys += part
        if cursor == 0:
            break
    return keys


# ------- LOG USER (once/day write) -------
async def log_user(bot, user):
    if not user: return
    uid = str(user.id)
    key = f"user:{bot}:{uid}"

    data = await get_user(bot, uid)
    today = today_str()

    # Write only once per day
    if data.get("last_seen") != today:
        await save_user(bot, uid, {
            "is_premium": str(bool(user.is_premium)),
            "last_seen": today,
            "first_seen": data.get("first_seen") or today
        })

        # increments
        await redis_incr(f"views:{bot}:{today}", 1)
        if not data:
            await redis_incr(f"joins:{bot}:{today}", 1)


# ------- COMMANDS -------
def build_handlers(botname):
    async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        await log_user(botname, update.effective_user)
        await update.message.reply_text("Logged. Use /me or /stats.")

    async def cmd_me(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        u = update.effective_user
        if u.is_premium:
            return await update.message.reply_text("✅ Premium")
        return await update.message.reply_text("❌ Not Premium")

    async def cmd_count(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if update.effective_user.id not in ADMIN_IDS:
            return await update.message.reply_text("Admins only.")
        keys = await list_user_keys(botname)
        total = len(keys)
        prem = 0
        for k in keys:
            d = await redis.hgetall(k)
            if d.get("is_premium") == "True":
                prem += 1
        pct = (prem/total*100) if total else 0
        await update.message.reply_text(
            f"👥 Total: {total}\n💎 Premium: {prem}\n📊 Rate: {pct:.1f}%"
        )

    async def cmd_stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if update.effective_user.id not in ADMIN_IDS:
            return await update.message.reply_text("Admins only.")

        keys = await list_user_keys(botname)
        total = len(keys)
        prem = 0

        for k in keys:
            d = await redis.hgetall(k)
            if d.get("is_premium") == "True":
                prem += 1

        pct = (prem/total*100) if total else 0
        active7 = 0
        active30 = 0

        now = datetime.now(timezone.utc).timestamp()
        for k in keys:
            d = await redis.hgetall(k)
            if not d.get("last_seen"): continue

            try:
                t = datetime.strptime(d["last_seen"], "%Y-%m-%d").timestamp()
            except:
                t = 0

            if t >= now - 7*86400: active7 += 1
            if t >= now - 30*86400: active30 += 1

        # monthly views
        mv = 0
        for i in range(30):
            day = (datetime.now(timezone.utc)-timedelta(days=i)).strftime("%Y-%m-%d")
            mv += await redis_int(f"views:{botname}:{day}")

        await update.message.reply_text(
f"""📈 Bot: {botname}
👥 Total Users: {total}
💎 Premium Users: {prem} ({pct:.1f}%)
🔥 Active (7d): {active7}
🔥 Active (30d): {active30}
📆 Monthly Views: {mv}"""
        )

    async def on_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        await log_user(botname, update.effective_user)

    return cmd_start, cmd_me, cmd_count, cmd_stats, on_message


# ------- RUN MULTIPLE BOTS -------
async def run_bot(botname, token):
    start, me, count, stats, on_msg = build_handlers(botname)

    app = ApplicationBuilder().token(token).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("me", me))
    app.add_handler(CommandHandler("count", count))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, on_msg))

    await app.initialize()
    await app.start()
    await app.updater.start_polling()
    print(f"Bot started: {botname}")
    return app


async def main():
    bots = []
    for name, token in BOTS.items():
        bots.append(await run_bot(name, token))

    print("All bots running...")
    while True:
        await asyncio.sleep(3600)


if __name__ == "__main__":
    asyncio.run(main())
