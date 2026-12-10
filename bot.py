import os
import logging
from dotenv import load_dotenv
from telegram import (
    Update,
    InputSticker,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    BotCommand,
    BotCommandScopeDefault,
    BotCommandScopeChat,
)
from telegram.ext import ApplicationBuilder, ContextTypes, CommandHandler, ConversationHandler, MessageHandler, CallbackQueryHandler, TypeHandler, filters
from telegram.error import RetryAfter, TimedOut, NetworkError, Forbidden
from datetime import datetime, timezone, timedelta
import html
import string
import random
import asyncio
import json
import zipfile
import threading
import math
import tempfile
import subprocess
from http.server import HTTPServer, BaseHTTPRequestHandler
from io import BytesIO
from PIL import Image
from translations import TRANSLATIONS

# Load environment variables
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
BACKUP_CHANNEL_ID = int(os.getenv("BACKUP_CHANNEL_ID", "0"))

BACKUP_FILENAME = "chanchalstkbot_backup.json"
BACKUP_CAPTION = "#chanchalstkbot_db"
IST = timezone(timedelta(hours=5, minutes=30))
IST_FORMAT = "%Y-%m-%d %I:%M:%S %p IST"
_backup_bot = None
_backup_task = None

def get_ist_now():
    return datetime.now(IST)

def now_ist_str():
    return get_ist_now().strftime(IST_FORMAT)

def format_to_ist(ts_str):
    if not ts_str:
        return ""
    if ts_str.endswith("IST"):
        return ts_str
    try:
        normalized = ts_str[:-1] + "+00:00" if ts_str.endswith("Z") else ts_str
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(IST).strftime(IST_FORMAT)
    except Exception:
        return ts_str

# Setup logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

def _write_json_file(path, data):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)

def _read_json_file(path, default):
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"Failed to read {path}: {e}")
    return default

async def _debounced_backup():
    try:
        await asyncio.sleep(5)
        if _backup_bot is not None:
            await push_backup_to_telegram(_backup_bot)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logger.warning(f"Scheduled backup failed: {e}")

def schedule_backup():
    global _backup_task
    if not BACKUP_CHANNEL_ID or _backup_bot is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _backup_task is not None and not _backup_task.done():
        _backup_task.cancel()
    _backup_task = loop.create_task(_debounced_backup())

def load_user_packs():
    data = _read_json_file('user_packs.json', {})
    return data if isinstance(data, dict) else {}

def save_user_packs(packs):
    _write_json_file('user_packs.json', packs)
    schedule_backup()

def load_user_langs():
    data = _read_json_file('user_langs.json', {})
    return data if isinstance(data, dict) else {}

def save_user_langs(langs):
    _write_json_file('user_langs.json', langs)
    schedule_backup()

def get_lang(user_id):
    langs = load_user_langs()
    return langs.get(str(user_id), 'en')

def add_user_pack(user_id, pack_name):
    packs = load_user_packs()
    user_id_str = str(user_id)
    if user_id_str not in packs:
        packs[user_id_str] = []
    if pack_name not in packs[user_id_str]:
        packs[user_id_str].append(pack_name)
    save_user_packs(packs)

def load_users():
    data = _read_json_file('users.json', {})
    if isinstance(data, list):
        return {str(uid): {} for uid in data}
    return data if isinstance(data, dict) else {}

def save_users(users):
    _write_json_file('users.json', users)
    schedule_backup()

def save_user(user_id, first_name="", username=""):
    users = load_users()
    user_id_str = str(user_id)
    now_ts = now_ist_str()
    profile = users.get(user_id_str)
    if not isinstance(profile, dict) or not profile:
        users[user_id_str] = {
            "first_name": first_name or "",
            "username": username or "",
            "joined_at": now_ts,
            "last_active": now_ts,
            "total_actions": 0,
        }
    else:
        if first_name:
            profile["first_name"] = first_name
        if username is not None:
            profile["username"] = username
        profile.setdefault("joined_at", now_ts)
        profile["last_active"] = now_ts
        profile.setdefault("total_actions", 0)
    save_users(users)

def load_user_logs():
    data = _read_json_file('user_logs.json', [])
    return data if isinstance(data, list) else []

def save_user_logs(logs):
    _write_json_file('user_logs.json', logs[-1000:])
    schedule_backup()

def get_all_unique_users():
    # Combine IDs from users.json, user_packs.json, and user_langs.json
    all_ids = set(load_users().keys())
    all_ids.update(load_user_packs().keys())
    all_ids.update(load_user_langs().keys())
    return list(all_ids)

async def track_activity_middleware(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or user.is_bot:
        return

    action = ""
    details = ""

    if update.message:
        msg = update.message
        if msg.text and msg.text.startswith('/'):
            action = msg.text.split()[0].split('@')[0]
            if action == "/broadcast":
                details = "(admin broadcast)"
            else:
                details = msg.text[len(action):].strip()[:120]
        elif msg.sticker:
            action = "sticker_sent"
            if msg.sticker.set_name:
                details = f"pack={msg.sticker.set_name}"
        elif msg.photo:
            action = "photo_sent"
        elif msg.document:
            action = "document_sent"
            details = (msg.document.file_name or "")[:120]
        elif msg.text:
            action = "text_input"
            details = msg.text.strip()[:120]
    elif update.callback_query:
        data = update.callback_query.data or ""
        action = f"callback:{data}"
        if data.startswith("setlang_"):
            details = f"lang={data.split('_', 1)[1]}"

    now_ts = now_ist_str()
    user_id_str = str(user.id)

    users = load_users()
    profile = users.get(user_id_str)
    if not isinstance(profile, dict) or not profile:
        profile = {
            "first_name": user.first_name or "",
            "username": user.username or "",
            "joined_at": now_ts,
            "last_active": now_ts,
            "total_actions": 0,
        }
    else:
        profile["first_name"] = user.first_name or profile.get("first_name", "")
        profile["username"] = user.username or ""
        profile.setdefault("joined_at", now_ts)
        profile["last_active"] = now_ts
        profile.setdefault("total_actions", 0)

    if action:
        profile["total_actions"] += 1
        logs = load_user_logs()
        logs.append({
            "timestamp": now_ts,
            "user_id": user_id_str,
            "username": user.username or "",
            "action": action,
            "details": details,
        })
        _write_json_file('user_logs.json', logs[-1000:])

    users[user_id_str] = profile
    _write_json_file('users.json', users)
    schedule_backup()

async def push_backup_to_telegram(bot):
    if not BACKUP_CHANNEL_ID:
        return False

    exported_at = now_ist_str()
    bundle = {
        "bot": "ChanchalStkBot",
        "exported_at": exported_at,
        "users": load_users(),
        "user_packs": load_user_packs(),
        "user_langs": load_user_langs(),
        "user_logs": load_user_logs(),
    }
    payload = json.dumps(bundle, ensure_ascii=False, indent=2).encode("utf-8")
    bio = BytesIO(payload)
    bio.name = BACKUP_FILENAME

    try:
        chat = await bot.get_chat(BACKUP_CHANNEL_ID)
        pinned = chat.pinned_message
        if pinned and pinned.document and pinned.document.file_name == BACKUP_FILENAME:
            try:
                await bot.delete_message(chat_id=BACKUP_CHANNEL_ID, message_id=pinned.message_id)
            except Exception as e:
                logger.warning(f"Could not delete previous pinned backup: {e}")

        sent_msg = await bot.send_document(
            chat_id=BACKUP_CHANNEL_ID,
            document=bio,
            caption=f"{BACKUP_CAPTION}\nUpdated: {exported_at}",
            disable_notification=True,
        )
        await bot.pin_chat_message(
            chat_id=BACKUP_CHANNEL_ID,
            message_id=sent_msg.message_id,
            disable_notification=True,
        )
        return True
    except Exception as e:
        logger.error(f"Failed to push backup to Telegram: {e}")
        return False

async def restore_backup_from_telegram(bot):
    if not BACKUP_CHANNEL_ID:
        return

    try:
        chat = await bot.get_chat(BACKUP_CHANNEL_ID)
        pinned = chat.pinned_message
        if not pinned or not pinned.document or pinned.document.file_name != BACKUP_FILENAME:
            logger.info("No matching pinned backup found for ChanchalStkBot; starting with local state.")
            return

        tg_file = await pinned.document.get_file()
        raw_bytes = await tg_file.download_as_bytearray()
        bundle = json.loads(bytes(raw_bytes).decode("utf-8"))

        if isinstance(bundle.get("users"), dict):
            _write_json_file('users.json', bundle["users"])
        if isinstance(bundle.get("user_packs"), dict):
            _write_json_file('user_packs.json', bundle["user_packs"])
        if isinstance(bundle.get("user_langs"), dict):
            _write_json_file('user_langs.json', bundle["user_langs"])
        if isinstance(bundle.get("user_logs"), list):
            _write_json_file('user_logs.json', bundle["user_logs"][-1000:])

        logger.info(
            f"Restored backup from Telegram: "
            f"{len(bundle.get('users', {}))} users, "
            f"{len(bundle.get('user_packs', {}))} pack owners, "
            f"{len(bundle.get('user_logs', []))} logs."
        )
    except Exception as e:
        logger.error(f"Failed to restore backup from Telegram: {e}")

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    lang = get_lang(user_id)
    t = TRANSLATIONS.get(lang, TRANSLATIONS['en'])
    
    keyboard = [
        [InlineKeyboardButton(t['btn_channel'], url="https://t.me/souldumpp"),
         InlineKeyboardButton(t['btn_menu'], callback_data="menu_commands")],
        [InlineKeyboardButton(t['btn_lang'], callback_data="menu_lang"),
         InlineKeyboardButton(t['btn_about'], callback_data="menu_about")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    if update.callback_query:
        await update.callback_query.edit_message_text(t['welcome'], reply_markup=reply_markup)
    else:
        await context.bot.send_message(chat_id=update.effective_chat.id, text=t['welcome'], reply_markup=reply_markup)

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    lang = get_lang(user_id)
    t = TRANSLATIONS.get(lang, TRANSLATIONS['en'])
    
    if update.callback_query:
        keyboard = [[InlineKeyboardButton("🔙 Back", callback_data="menu_main")]]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await update.callback_query.edit_message_text(t['help'], reply_markup=reply_markup)
    else:
        await context.bot.send_message(chat_id=update.effective_chat.id, text=t['help'])

async def about_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    lang = get_lang(user_id)
    t = TRANSLATIONS.get(lang, TRANSLATIONS['en'])
    
    if update.callback_query:
        keyboard = [[InlineKeyboardButton("🔙 Back", callback_data="menu_main")]]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await update.callback_query.edit_message_text(t['about'], reply_markup=reply_markup)
    else:
        await context.bot.send_message(chat_id=update.effective_chat.id, text=t['about'])

async def lang_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    lang = get_lang(user_id)
    t = TRANSLATIONS.get(lang, TRANSLATIONS['en'])
    
    keyboard = [
        [InlineKeyboardButton("🇬🇧 English", callback_data="setlang_en"),
         InlineKeyboardButton("🇷🇺 Русский", callback_data="setlang_ru")],
        [InlineKeyboardButton("🇸🇦 العربية", callback_data="setlang_ar"),
         InlineKeyboardButton("🇮🇷 فارسی", callback_data="setlang_fa")],
        [InlineKeyboardButton("🇮🇳 हिन्दी", callback_data="setlang_hi")],
        [InlineKeyboardButton("🔙 Back", callback_data="menu_main")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    if update.callback_query:
        await update.callback_query.edit_message_text(t['lang_prompt'], reply_markup=reply_markup)
    else:
        await context.bot.send_message(chat_id=update.effective_chat.id, text=t['lang_prompt'], reply_markup=reply_markup)

async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    if query.data == "menu_main":
        await start_command(update, context)
    elif query.data == "menu_about":
        await about_command(update, context)
    elif query.data == "menu_commands":
        await help_command(update, context)
    elif query.data == "menu_lang":
        await lang_command(update, context)
    elif query.data.startswith("setlang_"):
        new_lang = query.data.split("_")[1]
        user_id = str(update.effective_user.id)
        langs = load_user_langs()
        langs[user_id] = new_lang
        save_user_langs(langs)
        await start_command(update, context)

WAITING_FOR_STICKER = 1
COLLECTING_MIX_STICKERS = 2
ADD_STICKER_NEW = 3
ADD_STICKER_TARGET = 4
DEL_PACK_TARGET = 5
DEL_STICKER_TARGET = 6
DEL_PACK_CONFIRM = 9
SETPACKICON_TARGET = 10
SETPACKICON_ICON = 11
RENAMEPACK_TARGET = 12
RENAMEPACK_TITLE = 13
EDITSTICKER_TARGET = 14
EDITSTICKER_EMOJI = 15
MAKESTICKER_PHOTO = 16
TOWHATSAPP_TARGET = 17

MERGEPACK_PACK1 = 18
MERGEPACK_PACK2 = 19
APPENDPACK_DEST = 20
APPENDPACK_SRC = 21

MERGEPACK_CONFIRM_PARTIAL = 22
APPENDPACK_CONFIRM_PARTIAL = 23

NEWPACK_TITLE = 24
NEWPACK_FIRST_STICKER = 25
NEWPACK_EMOJI = 26

async def clonepack_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [[InlineKeyboardButton("Cancel", callback_data="cancel_clone")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    text = "Which pack are we borrowing?\nSend me any sticker from it, paste its pack link, or send a custom emoji."
    
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(text, reply_markup=reply_markup)
    else:
        await update.message.reply_text(text, reply_markup=reply_markup)
        
    return WAITING_FOR_STICKER


async def cancel_clone_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):

    await update.callback_query.answer()
    await update.callback_query.edit_message_text("Cloning cancelled.")
    return ConversationHandler.END

async def clonepack_receive_sticker(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Attempt to clear the inline keyboard from the previous message
    try:
        if update.message and update.message.reply_to_message:
            await update.message.reply_to_message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    set_name = None
    if update.message.sticker:
        set_name = update.message.sticker.set_name
    elif update.message.text:
        text = update.message.text
        if "addstickers/" in text:
            set_name = text.split("addstickers/")[-1].split("?")[0].split("/")[0].strip()
        else:
            set_name = text.strip()

    if not set_name:
        await update.message.reply_text("I couldn't find a valid pack. Please send a sticker, an emoji, or a valid link.")
        return WAITING_FOR_STICKER
    
    status_msg = await update.message.reply_text(f"Found the pack: {set_name}. Cloning has started! This might take a minute...\n⏳ Please wait...")
    
    try:
        # Get the original sticker set
        sticker_set = await context.bot.get_sticker_set(set_name)
        
        # Get bot username
        bot_info = await context.bot.get_me()
        bot_username = bot_info.username
        
        # Create a unique short name for the new pack
        random_string = ''.join(random.choices(string.ascii_lowercase + string.digits, k=5))
        new_pack_name = f"clone_{update.effective_user.id}_{random_string}_by_{bot_username}"
        new_pack_title = f"{sticker_set.title[:50]} (Cloned)"
        
        # We can add up to 50 stickers in create_new_sticker_set
        max_initial_stickers = 50
        initial_stickers_list = sticker_set.stickers[:max_initial_stickers]
        remaining_stickers_list = sticker_set.stickers[max_initial_stickers:]
        
        # Determine the format from the first sticker
        first_sticker = sticker_set.stickers[0]
        sticker_format = "animated" if first_sticker.is_animated else ("video" if first_sticker.is_video else "static")
        
        # Instead of downloading the stickers, we can just pass the file_id!
        # This completely bypasses download/upload rate limits because Telegram already has the files.
        input_stickers = []
        for s in initial_stickers_list:
            input_stickers.append(InputSticker(s.file_id, [s.emoji or "👍"], format=sticker_format))
            
        # Create the new sticker set with up to 50 stickers at once
        while True:
            try:
                await context.bot.create_new_sticker_set(
                    user_id=update.effective_user.id,
                    name=new_pack_name,
                    title=new_pack_title,
                    stickers=input_stickers,
                    sticker_type=sticker_set.sticker_type,
                    read_timeout=120,
                    write_timeout=120,
                    connect_timeout=120
                )
                break
            except RetryAfter as e:
                logger.warning(f"Rate limited while creating pack. Waiting for {e.retry_after} seconds...")
                await asyncio.sleep(e.retry_after + 1)
            except (TimedOut, NetworkError) as e:
                logger.warning(f"Network error during pack creation: {e}. Retrying in 5 seconds...")
                await asyncio.sleep(5)
        
        added_count = len(input_stickers)
        
        # Add the rest of the stickers one by one using file_ids (if there are > 50)
        for s in remaining_stickers_list:
            while True:
                try:
                    await context.bot.add_sticker_to_set(
                        user_id=update.effective_user.id,
                        name=new_pack_name,
                        sticker=InputSticker(s.file_id, [s.emoji or "👍"], format=sticker_format),
                        read_timeout=60,
                        write_timeout=60,
                        connect_timeout=60
                    )
                    break
                except RetryAfter as e:
                    logger.warning(f"Rate limited by Telegram. Waiting for {e.retry_after} seconds...")
                    await asyncio.sleep(e.retry_after + 1)
                except (TimedOut, NetworkError) as e:
                    logger.warning(f"Network error/timeout during upload: {e}. Retrying in 5 seconds...")
                    await asyncio.sleep(5)
            
            added_count += 1
            await asyncio.sleep(0.1) # Add a tiny delay
                
        add_user_pack(update.effective_user.id, new_pack_name)
        
        keyboard = [
            [InlineKeyboardButton("Open pack", url=f"https://t.me/addstickers/{new_pack_name}")],
            [InlineKeyboardButton("Clone another", callback_data="clonepack_start")]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        
        await status_msg.delete()
        await update.message.reply_text(
            f"✅ Pack successfully cloned! ({added_count} stickers)\n"
            f"Here is your new pack: t.me/addstickers/{new_pack_name}",
            reply_markup=reply_markup
        )
    except Exception as e:
        logger.error(f"Error cloning pack: {e}")
        try:
            await status_msg.delete()
        except:
            pass
        await update.message.reply_text(f"Failed to clone the pack. Error: {e}")
        
    return ConversationHandler.END

async def abort_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Operation aborted.")
    return ConversationHandler.END

async def addsticker_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Send the new sticker you want to add. Send /abort to cancel.")
    return ADD_STICKER_NEW

async def addsticker_receive_new(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.sticker:
        await update.message.reply_text("Please send a sticker.")
        return ADD_STICKER_NEW
    context.user_data['new_sticker_file_id'] = update.message.sticker.file_id
    context.user_data['new_sticker_emoji'] = update.message.sticker.emoji or "👍"
    await update.message.reply_text("Great! Now send me any sticker from the pack you want to add this to.")
    return ADD_STICKER_TARGET

async def addsticker_receive_target(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.sticker or not update.message.sticker.set_name:
        await update.message.reply_text("Please send a sticker that belongs to a pack you own.")
        return ADD_STICKER_TARGET
    
    set_name = update.message.sticker.set_name
    sticker_format = "animated" if update.message.sticker.is_animated else ("video" if update.message.sticker.is_video else "static")
    
    try:
        await context.bot.add_sticker_to_set(
            user_id=update.effective_user.id,
            name=set_name,
            sticker=InputSticker(context.user_data['new_sticker_file_id'], [context.user_data['new_sticker_emoji']], format=sticker_format)
        )
        await update.message.reply_text(f"✅ Sticker added to t.me/addstickers/{set_name}!")
    except Exception as e:
        await update.message.reply_text(f"Failed to add sticker (make sure you own the pack). Error: {e}")
    return ConversationHandler.END

async def delpack_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    packs = load_user_packs()
    user_id_str = str(update.effective_user.id)
    
    if user_id_str not in packs or not packs[user_id_str]:
        await update.message.reply_text("You haven't created any packs with me yet! Nothing to delete.")
        return ConversationHandler.END
        
    keyboard = []
    for pack in packs[user_id_str]:
        keyboard.append([InlineKeyboardButton(pack, callback_data=f"delpack_{pack}")])
    keyboard.append([InlineKeyboardButton("Cancel Pack Deletion", callback_data="cancel_delpack")])
    
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text("Tap on the pack you want to completely DELETE:", reply_markup=reply_markup)
    return DEL_PACK_TARGET

async def delpack_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    if query.data == "cancel_delpack":
        await query.edit_message_text("Pack deletion cancelled.")
        return ConversationHandler.END
        
    set_name = query.data.replace("delpack_", "")
    context.user_data['pack_to_delete'] = set_name
    
    keyboard = [
        [InlineKeyboardButton("⚠️ Yes, permanently delete it!", callback_data="confirm_delete")],
        [InlineKeyboardButton("No, go back", callback_data="back_to_delpack")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await query.edit_message_text(
        f"Are you absolutely sure you want to permanently delete the pack:\n**{set_name}**?", 
        reply_markup=reply_markup,
        parse_mode="Markdown"
    )
    return DEL_PACK_CONFIRM

async def delpack_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    if query.data == "cancel_delpack":
        await query.edit_message_text("Pack deletion cancelled.")
        return ConversationHandler.END
        
    if query.data == "back_to_delpack":
        packs = load_user_packs()
        user_id_str = str(update.effective_user.id)
        
        keyboard = []
        if user_id_str in packs:
            for pack in packs[user_id_str]:
                keyboard.append([InlineKeyboardButton(pack, callback_data=f"delpack_{pack}")])
        keyboard.append([InlineKeyboardButton("Cancel Pack Deletion", callback_data="cancel_delpack")])
        
        reply_markup = InlineKeyboardMarkup(keyboard)
        await query.edit_message_text("Tap on the pack you want to completely DELETE:", reply_markup=reply_markup)
        return DEL_PACK_TARGET
        
    set_name = context.user_data.get('pack_to_delete')
    if not set_name:
        await query.edit_message_text("Error: Couldn't find the pack name to delete.")
        return ConversationHandler.END
        
    try:
        await context.bot.delete_sticker_set(name=set_name)
        
        # Remove from our database
        packs = load_user_packs()
        user_id_str = str(update.effective_user.id)
        if user_id_str in packs and set_name in packs[user_id_str]:
            packs[user_id_str].remove(set_name)
            save_user_packs(packs)
            
        await query.edit_message_text(f"✅ Pack **{set_name}** has been permanently deleted.", parse_mode="Markdown")
    except Exception as e:
        await query.edit_message_text(f"Failed to delete pack (it might have already been deleted). Error: {e}")
        
    context.user_data['pack_to_delete'] = None
    return ConversationHandler.END

async def delsticker_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Send the specific sticker you want to REMOVE from its pack. Send /abort to cancel.")
    return DEL_STICKER_TARGET

async def delsticker_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.sticker:
        await update.message.reply_text("Please send the sticker.")
        return DEL_STICKER_TARGET
    try:
        await context.bot.delete_sticker_from_set(sticker=update.message.sticker.file_id)
        await update.message.reply_text("✅ Sticker removed from the pack successfully.")
    except Exception as e:
        await update.message.reply_text(f"Failed to remove sticker. Error: {e}")
    return ConversationHandler.END

# --- SETPACKICON ---
async def setpackicon_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    packs = load_user_packs()
    user_id_str = str(update.effective_user.id)
    if user_id_str not in packs or not packs[user_id_str]:
        await update.message.reply_text("You haven't created any packs with me yet!")
        return ConversationHandler.END
    keyboard = []
    for pack in packs[user_id_str]:
        keyboard.append([InlineKeyboardButton(pack, callback_data=f"seticon_{pack}")])
    keyboard.append([InlineKeyboardButton("Cancel", callback_data="cancel_icon")])
    await update.message.reply_text("Select the pack you want to set an icon for:", reply_markup=InlineKeyboardMarkup(keyboard))
    return SETPACKICON_TARGET

async def setpackicon_receive_pack(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data == "cancel_icon":
        await query.edit_message_text("Cancelled.")
        return ConversationHandler.END
    set_name = query.data.replace("seticon_", "")
    context.user_data['icon_pack'] = set_name
    await query.edit_message_text(f"Send me a sticker to use as the new icon for **{set_name}**.", parse_mode="Markdown")
    return SETPACKICON_ICON

async def setpackicon_receive_icon(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.sticker:
        await update.message.reply_text("Please send a sticker.")
        return SETPACKICON_ICON
    set_name = context.user_data['icon_pack']
    sticker_format = "animated" if update.message.sticker.is_animated else ("video" if update.message.sticker.is_video else "static")
    try:
        await context.bot.set_sticker_set_thumbnail(
            name=set_name,
            user_id=update.effective_user.id,
            thumbnail=update.message.sticker.file_id,
            format=sticker_format
        )
        await update.message.reply_text(f"✅ Icon set successfully for t.me/addstickers/{set_name}")
    except Exception as e:
        await update.message.reply_text(f"Failed to set icon. Error: {e}")
    return ConversationHandler.END

# --- RENAMEPACK ---
async def renamepack_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    packs = load_user_packs()
    user_id_str = str(update.effective_user.id)
    if user_id_str not in packs or not packs[user_id_str]:
        await update.message.reply_text("You haven't created any packs with me yet!")
        return ConversationHandler.END
    keyboard = []
    for pack in packs[user_id_str]:
        keyboard.append([InlineKeyboardButton(pack, callback_data=f"rename_{pack}")])
    keyboard.append([InlineKeyboardButton("Cancel", callback_data="cancel_rename")])
    await update.message.reply_text("Select the pack you want to rename:", reply_markup=InlineKeyboardMarkup(keyboard))
    return RENAMEPACK_TARGET

async def renamepack_receive_pack(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data == "cancel_rename":
        await query.edit_message_text("Cancelled.")
        return ConversationHandler.END
    set_name = query.data.replace("rename_", "")
    context.user_data['rename_pack'] = set_name
    await query.edit_message_text(f"Send me the new title for **{set_name}**.", parse_mode="Markdown")
    return RENAMEPACK_TITLE

async def renamepack_receive_title(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.text:
        await update.message.reply_text("Please send text for the new title.")
        return RENAMEPACK_TITLE
    set_name = context.user_data['rename_pack']
    try:
        await context.bot.set_sticker_set_title(name=set_name, title=update.message.text)
        await update.message.reply_text(f"✅ Pack renamed successfully to '{update.message.text}'.")
    except Exception as e:
        await update.message.reply_text(f"Failed to rename pack. Error: {e}")
    return ConversationHandler.END

# --- EDITSTICKER ---
async def editsticker_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Send the specific sticker you want to edit emojis for. Send /abort to cancel.")
    return EDITSTICKER_TARGET

async def editsticker_receive_sticker(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.sticker:
        await update.message.reply_text("Please send a sticker.")
        return EDITSTICKER_TARGET
    context.user_data['edit_sticker_id'] = update.message.sticker.file_id
    await update.message.reply_text("Now send me the new emojis for this sticker (e.g. 😃 🔥).")
    return EDITSTICKER_EMOJI

async def editsticker_receive_emoji(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.text:
        await update.message.reply_text("Please send emojis as text.")
        return EDITSTICKER_EMOJI
    emojis = [c for c in update.message.text if not c.isspace()]
    if not emojis:
        await update.message.reply_text("No valid emojis found. Try again.")
        return EDITSTICKER_EMOJI
    try:
        await context.bot.set_sticker_emoji_list(sticker=context.user_data['edit_sticker_id'], emoji_list=emojis)
        await update.message.reply_text("✅ Sticker emojis updated successfully.")
    except Exception as e:
        await update.message.reply_text(f"Failed to update emojis. Error: {e}")
    return ConversationHandler.END

# --- MAKESTICKER ---
async def makesticker_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Send me any picture or image file, and I will instantly turn it into a perfectly formatted Telegram sticker! Send /abort to cancel.")
    return MAKESTICKER_PHOTO

async def makesticker_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.photo:
        file = await update.message.photo[-1].get_file()
    elif update.message.document and update.message.document.mime_type and update.message.document.mime_type.startswith('image/'):
        file = await update.message.document.get_file()
    else:
        await update.message.reply_text("Please send an image (like a JPG, PNG, or uncompressed image file).")
        return MAKESTICKER_PHOTO
        
    status_msg = await update.message.reply_text("Processing your image... ⏳")
    
    try:
        # Download file to memory
        file_bytes = await file.download_as_bytearray()
        
        # Process with Pillow
        img = Image.open(BytesIO(file_bytes)).convert("RGBA")
        
        # Telegram requires exactly 512 on one side, <=512 on the other
        width, height = img.size
        if width > height:
            new_width = 512
            new_height = int(512 * (height / width))
        else:
            new_height = 512
            new_width = int(512 * (width / height))
            
        img = img.resize((new_width, new_height), Image.Resampling.LANCZOS)
        
        # Save as WEBP
        out_io = BytesIO()
        img.save(out_io, format="WEBP")
        out_io.seek(0)
        out_io.name = "sticker.webp" # Telegram sometimes requires a filename
        
        # Send back as a sticker
        await context.bot.send_sticker(
            chat_id=update.effective_chat.id, 
            sticker=out_io,
            reply_to_message_id=update.message.message_id
        )
        await status_msg.edit_text("✅ Success! Here is your new sticker. You can now use it, or forward it to /addsticker to add it to a pack.")
        
    except Exception as e:
        logger.error(f"Error making sticker: {e}")
        await status_msg.edit_text(f"Failed to process the image. Error: {e}")
        
    return ConversationHandler.END

# --- TOWHATSAPP ---
async def towhatsapp_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Send me a sticker from the pack you want to export to WhatsApp! I'll package it up for you. Send /abort to cancel.")
    return TOWHATSAPP_TARGET

async def towhatsapp_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.sticker:
        await update.message.reply_text("Please send a valid sticker.")
        return TOWHATSAPP_TARGET
        
    set_name = update.message.sticker.set_name
    if not set_name:
        await update.message.reply_text("This sticker doesn't belong to any pack!")
        return ConversationHandler.END
        
    status_msg = await update.message.reply_text(f"Fetching pack '{set_name}'... This might take a minute! ⏳")
    
    try:
        sticker_set = await context.bot.get_sticker_set(set_name)
        
        # WhatsApp limits packs to 30 stickers. We export the first 30 for safety/speed.
        stickers_to_dl = sticker_set.stickers[:30]
        
        zip_buffer = BytesIO()
        with zipfile.ZipFile(zip_buffer, 'w') as zip_file:
            for i, sticker in enumerate(stickers_to_dl):
                file = await context.bot.get_file(sticker.file_id)
                file_bytes = await file.download_as_bytearray()
                # Save into zip (use .webp as they are animated/static webp)
                zip_file.writestr(f"sticker_{i+1}.webp", file_bytes)
                
        zip_buffer.seek(0)
        zip_buffer.name = f"{set_name}_whatsapp.zip"
        
        await context.bot.send_document(
            chat_id=update.effective_chat.id,
            document=zip_buffer,
            caption=(
                f"✅ **Pack Exported!**\n\n"
                f"I've bundled {len(stickers_to_dl)} stickers into this `.zip` file.\n\n"
                f"**How to use on WhatsApp:**\n"
                f"1. Download and extract this `.zip` file on your phone.\n"
                f"2. Download any free 'Sticker Maker' app from the Play/App Store.\n"
                f"3. Select the extracted images in the app to instantly add them to WhatsApp!"
            ),
            parse_mode="Markdown"
        )
        await status_msg.delete()
        
    except Exception as e:
        logger.error(f"Error exporting pack: {e}")
        await status_msg.edit_text(f"Failed to export pack. Error: {e}")
        
    return ConversationHandler.END



async def vault_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    packs = load_user_packs()
    user_id_str = str(update.effective_user.id)
    
    if user_id_str not in packs or not packs[user_id_str]:
        await update.message.reply_text("Your vault is empty! Try cloning a pack first with /clonepack.")
        return
        
    text = "Here are the sticker packs in your vault:\n\n"
    for idx, pack in enumerate(packs[user_id_str], 1):
        text += f"{idx}. t.me/addstickers/{pack}\n"
        
    await update.message.reply_text(text)

async def mix_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['mix_stickers'] = []
    
    keyboard = [[InlineKeyboardButton("Cancel", callback_data="cancel_mix")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    text = "Send me the stickers you want to mix into a new pack! 🎨\nSend them one by one. When you're done, tap Finish below or type /done."
    
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(text, reply_markup=reply_markup)
    else:
        await update.message.reply_text(text, reply_markup=reply_markup)
        
    return COLLECTING_MIX_STICKERS

async def mix_receive_sticker(update: Update, context: ContextTypes.DEFAULT_TYPE):
    sticker = update.message.sticker
    if not sticker:
        await update.message.reply_text("Please send a sticker, or type /done when finished.")
        return COLLECTING_MIX_STICKERS
        
    context.user_data['mix_stickers'].append(sticker)
    
    keyboard = [
        [InlineKeyboardButton("Finish & Create Pack", callback_data="finish_mix")],
        [InlineKeyboardButton("Cancel", callback_data="cancel_mix")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(f"Added! You have {len(context.user_data['mix_stickers'])} stickers in your mix.", reply_markup=reply_markup)
    return COLLECTING_MIX_STICKERS

async def mix_finish(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.callback_query:
        await update.callback_query.answer()
        message = update.callback_query.message
        user = update.effective_user
        # Remove buttons
        await message.edit_reply_markup(reply_markup=None)
    else:
        message = update.message
        user = update.effective_user
        
    stickers = context.user_data.get('mix_stickers', [])
    if not stickers:
        await message.reply_text("You didn't send any stickers!")
        return ConversationHandler.END
        
    await message.reply_text("Crafting your mixed pack... This might take a moment!")
    
    try:
        bot_info = await context.bot.get_me()
        random_string = ''.join(random.choices(string.ascii_lowercase + string.digits, k=5))
        new_pack_name = f"mix_{user.id}_{random_string}_by_{bot_info.username}"
        new_pack_title = f"Mixed Pack {random_string}"
        
        first_sticker = stickers[0]
        sticker_format = "animated" if first_sticker.is_animated else ("video" if first_sticker.is_video else "static")
        
        input_stickers = []
        for s in stickers[:50]:
            input_stickers.append(InputSticker(s.file_id, [s.emoji or "👍"], format=sticker_format))
            
        while True:
            try:
                await context.bot.create_new_sticker_set(
                    user_id=user.id,
                    name=new_pack_name,
                    title=new_pack_title,
                    stickers=input_stickers,
                    sticker_type="regular",
                    read_timeout=120,
                    write_timeout=120,
                    connect_timeout=120
                )
                break
            except RetryAfter as e:
                logger.warning(f"Rate limited while creating mixed pack. Waiting for {e.retry_after} seconds...")
                await asyncio.sleep(e.retry_after + 1)
            except (TimedOut, NetworkError) as e:
                logger.warning(f"Network error during mixed pack creation: {e}. Retrying in 5 seconds...")
                await asyncio.sleep(5)
                
        added_count = len(input_stickers)
        
        # Add the rest of the stickers one by one using file_ids (if there are > 50)
        for s in stickers[50:]:
            while True:
                try:
                    await context.bot.add_sticker_to_set(
                        user_id=user.id,
                        name=new_pack_name,
                        sticker=InputSticker(s.file_id, [s.emoji or "👍"], format=sticker_format)
                    )
                    added_count += 1
                    break
                except RetryAfter as e:
                    logger.warning(f"Rate limited while adding sticker to mix. Waiting for {e.retry_after} seconds...")
                    await asyncio.sleep(e.retry_after + 1)
                except (TimedOut, NetworkError) as e:
                    logger.warning(f"Network error adding sticker to mix: {e}. Retrying in 5 seconds...")
                    await asyncio.sleep(5)
                except Exception as e:
                    logger.error(f"Error adding sticker to mix: {e}")
                    break
        
        add_user_pack(user.id, new_pack_name)
        
        keyboard = [
            [InlineKeyboardButton("Open pack", url=f"https://t.me/addstickers/{new_pack_name}")],
            [InlineKeyboardButton("Mix another", callback_data="mix_start")]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        
        await message.reply_text(
            f"✅ Mix successfully created! ({added_count} stickers)\n"
            f"Here is your new pack: t.me/addstickers/{new_pack_name}",
            reply_markup=reply_markup
        )
    except Exception as e:
        logger.error(f"Error creating mixed pack: {e}")
        await message.reply_text(f"Failed to create the mix. Error: {e}")
        
    context.user_data['mix_stickers'] = []
    return ConversationHandler.END



# --- MERGE PACKS FEATURE ---
async def mergepacks_start(update, context):
    await update.message.reply_text("Send me a sticker from the **FIRST** pack you want to merge. (Send /abort to cancel)", parse_mode="Markdown")
    return MERGEPACK_PACK1

async def mergepacks_receive_first(update, context):
    context.user_data['merge_pack1'] = update.message.sticker.set_name
    if not context.user_data['merge_pack1']:
        await update.message.reply_text("That sticker doesn't belong to a pack. Try again.")
        return MERGEPACK_PACK1
    await update.message.reply_text("Got it! Now send me a sticker from the **SECOND** pack you want to merge.", parse_mode="Markdown")
    return MERGEPACK_PACK2

async def mergepacks_receive_second(update, context):
    pack2_name = update.message.sticker.set_name
    if not pack2_name:
        await update.message.reply_text("That sticker doesn't belong to a pack. Try again.")
        return MERGEPACK_PACK2
        
    pack1_name = context.user_data['merge_pack1']
    
    status_msg = await update.message.reply_text("Fetching packs and calculating... Please wait ⏳")
    
    try:
        pack1 = await context.bot.get_sticker_set(pack1_name)
        pack2 = await context.bot.get_sticker_set(pack2_name)
        
        all_stickers = list(pack1.stickers) + list(pack2.stickers)
        
        if len(all_stickers) > 120:
            can_add = 120 - len(pack1.stickers)
            context.user_data['merge_pack2_name'] = pack2_name
            context.user_data['merge_pack2_limit'] = can_add
            
            keyboard = [
                [InlineKeyboardButton(f"Merge {can_add} stickers", callback_data="merge_partial")],
                [InlineKeyboardButton("Cancel", callback_data="cancel_merge_partial")]
            ]
            await status_msg.edit_text(
                f"⚠️ The combined total is {len(all_stickers)} stickers, which exceeds the 120 limit.\n"
                f"I can only add {can_add} stickers from the second pack. Do you want to proceed with a partial merge?",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
            return MERGEPACK_CONFIRM_PARTIAL
            
        await status_msg.edit_text("Merging packs... Please wait ⏳")
        return await _process_merge(update, context, pack1_name, pack2_name, len(pack2.stickers), status_msg)
        
    except Exception as e:
        logger.error(f"Error merging packs: {e}")
        await status_msg.edit_text(f"❌ Failed to process packs: {e}")
        return ConversationHandler.END

async def mergepacks_confirm_partial(update, context):
    query = update.callback_query
    await query.answer()
    
    if query.data == "cancel_merge_partial":
        await query.edit_message_text("❌ Merge cancelled.")
        return ConversationHandler.END
        
    pack1_name = context.user_data['merge_pack1']
    pack2_name = context.user_data['merge_pack2_name']
    limit = context.user_data['merge_pack2_limit']
    
    await query.edit_message_text("Merging packs partially... Please wait ⏳")
    return await _process_merge(update, context, pack1_name, pack2_name, limit, query.message)

async def _process_merge(update, context, pack1_name, pack2_name, limit2, status_msg):
    try:
        pack1 = await context.bot.get_sticker_set(pack1_name)
        pack2 = await context.bot.get_sticker_set(pack2_name)
        
        all_stickers = list(pack1.stickers) + list(pack2.stickers)[:limit2]
            
        bot_info = await context.bot.get_me()
        random_string = ''.join(random.choices(string.ascii_lowercase + string.digits, k=5))
        new_pack_name = f"merge_{update.effective_user.id if update.message else update.callback_query.from_user.id}_{random_string}_by_{bot_info.username}"
        new_pack_title = f"Merged Pack {random_string}"
        
        first_sticker = all_stickers[0]
        sticker_format = "animated" if first_sticker.is_animated else ("video" if first_sticker.is_video else "static")
        
        input_stickers = []
        for s in all_stickers[:50]:
            input_stickers.append(InputSticker(s.file_id, [s.emoji or "👍"], format=sticker_format))
            
        while True:
            try:
                await context.bot.create_new_sticker_set(
                    user_id=update.effective_user.id if update.message else update.callback_query.from_user.id,
                    name=new_pack_name,
                    title=new_pack_title,
                    stickers=input_stickers,
                    sticker_type="regular",
                    read_timeout=120,
                    write_timeout=120,
                    connect_timeout=120
                )
                break
            except RetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except (TimedOut, NetworkError) as e:
                await asyncio.sleep(5)
                
        added_count = len(input_stickers)
        for s in all_stickers[50:]:
            while True:
                try:
                    await context.bot.add_sticker_to_set(
                        user_id=update.effective_user.id if update.message else update.callback_query.from_user.id,
                        name=new_pack_name,
                        sticker=InputSticker(s.file_id, [s.emoji or "👍"], format=sticker_format)
                    )
                    added_count += 1
                    break
                except RetryAfter as e:
                    await asyncio.sleep(e.retry_after + 1)
                except (TimedOut, NetworkError) as e:
                    await asyncio.sleep(5)
                    
        add_user_pack(update.effective_user.id if update.message else update.callback_query.from_user.id, new_pack_name)
        
        keyboard = [[InlineKeyboardButton("Open Merged Pack", url=f"https://t.me/addstickers/{new_pack_name}")]]
        await status_msg.delete()
        if update.message:
            await update.message.reply_text(
                f"✅ Packs successfully merged! ({added_count} stickers)\nHere is your new pack: t.me/addstickers/{new_pack_name}",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
        else:
            await update.callback_query.message.reply_text(
                f"✅ Packs successfully merged! ({added_count} stickers)\nHere is your new pack: t.me/addstickers/{new_pack_name}",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
    except Exception as e:
        logger.error(f"Error merging packs: {e}")
        await status_msg.edit_text(f"❌ Failed to merge packs: {e}")
        
    return ConversationHandler.END


# --- APPEND PACK FEATURE ---
async def appendpack_start(update, context):
    await update.message.reply_text("Send me a sticker from the **DESTINATION** pack (must be a pack created by me!). Send /abort to cancel.", parse_mode="Markdown")
    return APPENDPACK_DEST

async def appendpack_receive_dest(update, context):
    pack_name = update.message.sticker.set_name
    if not pack_name:
        await update.message.reply_text("That sticker doesn't belong to a pack. Try again.")
        return APPENDPACK_DEST
        
    bot_info = await context.bot.get_me()
    if not pack_name.endswith(f"_by_{bot_info.username}"):
        await update.message.reply_text(f"❌ I can only add stickers to packs that I created (names ending in _by_{bot_info.username}). Try another one.")
        return APPENDPACK_DEST
        
    context.user_data['append_dest_pack'] = pack_name
    await update.message.reply_text("Got it! Now send me a sticker from the **SOURCE** pack you want to append to it.", parse_mode="Markdown")
    return APPENDPACK_SRC

async def appendpack_receive_src(update, context):
    src_pack_name = update.message.sticker.set_name
    if not src_pack_name:
        await update.message.reply_text("That sticker doesn't belong to a pack. Try again.")
        return APPENDPACK_SRC
        
    dest_pack_name = context.user_data['append_dest_pack']
    status_msg = await update.message.reply_text("Fetching packs and calculating... Please wait ⏳")
    
    try:
        dest_pack = await context.bot.get_sticker_set(dest_pack_name)
        src_pack = await context.bot.get_sticker_set(src_pack_name)
        
        total_len = len(dest_pack.stickers) + len(src_pack.stickers)
        if total_len > 120:
            can_add = 120 - len(dest_pack.stickers)
            if can_add <= 0:
                await status_msg.edit_text("❌ Cannot append! The destination pack is already full (120 stickers).")
                return ConversationHandler.END
                
            context.user_data['append_src_pack'] = src_pack_name
            context.user_data['append_limit'] = can_add
            
            keyboard = [
                [InlineKeyboardButton(f"Append {can_add} stickers", callback_data="append_partial")],
                [InlineKeyboardButton("Cancel", callback_data="cancel_append_partial")]
            ]
            await status_msg.edit_text(
                f"⚠️ The destination pack already has {len(dest_pack.stickers)} stickers. Adding the full pack would exceed the 120 limit.\n"
                f"I can only add {can_add} more stickers. Do you want to proceed partially?",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
            return APPENDPACK_CONFIRM_PARTIAL
            
        await status_msg.edit_text("Appending packs... Please wait ⏳")
        return await _process_append(update, context, dest_pack_name, src_pack_name, len(src_pack.stickers), status_msg)
    
    except Exception as e:
        logger.error(f"Error appending packs: {e}")
        await status_msg.edit_text(f"❌ Failed to process packs: {e}")
        return ConversationHandler.END

async def appendpack_confirm_partial(update, context):
    query = update.callback_query
    await query.answer()
    
    if query.data == "cancel_append_partial":
        await query.edit_message_text("❌ Append cancelled.")
        return ConversationHandler.END
        
    dest_pack_name = context.user_data['append_dest_pack']
    src_pack_name = context.user_data['append_src_pack']
    limit = context.user_data['append_limit']
    
    await query.edit_message_text("Appending packs partially... Please wait ⏳")
    return await _process_append(update, context, dest_pack_name, src_pack_name, limit, query.message)

async def _process_append(update, context, dest_pack_name, src_pack_name, limit, status_msg):
    try:
        src_pack = await context.bot.get_sticker_set(src_pack_name)
        first_sticker = src_pack.stickers[0]
        sticker_format = "animated" if first_sticker.is_animated else ("video" if first_sticker.is_video else "static")
        
        added_count = 0
        for s in list(src_pack.stickers)[:limit]:
            while True:
                try:
                    await context.bot.add_sticker_to_set(
                        user_id=update.effective_user.id if update.message else update.callback_query.from_user.id,
                        name=dest_pack_name,
                        sticker=InputSticker(s.file_id, [s.emoji or "👍"], format=sticker_format)
                    )
                    added_count += 1
                    break
                except RetryAfter as e:
                    await asyncio.sleep(e.retry_after + 1)
                except (TimedOut, NetworkError) as e:
                    await asyncio.sleep(5)
                    
        keyboard = [[InlineKeyboardButton("Open Updated Pack", url=f"https://t.me/addstickers/{dest_pack_name}")]]
        await status_msg.delete()
        if update.message:
            await update.message.reply_text(
                f"✅ Pack successfully appended! Added {added_count} stickers.\nHere is your updated pack: t.me/addstickers/{dest_pack_name}",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
        else:
            await update.callback_query.message.reply_text(
                f"✅ Pack successfully appended! Added {added_count} stickers.\nHere is your updated pack: t.me/addstickers/{dest_pack_name}",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
    except Exception as e:
        logger.error(f"Error appending packs: {e}")
        await status_msg.edit_text(f"❌ Failed to append packs: {e}")
        
    return ConversationHandler.END

async def cancel_mix_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    await update.callback_query.edit_message_text("Mix cancelled.")
    context.user_data['mix_stickers'] = []
    return ConversationHandler.END

# --- NEWPACK ---
async def newpack_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [[InlineKeyboardButton("Cancel", callback_data="cancel_newpack")]]
    await update.message.reply_text(
        "Let's create a new sticker pack! 🎨\n\nSend me the **title** for your new pack:",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown"
    )
    return NEWPACK_TITLE

async def cancel_newpack_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    await update.callback_query.edit_message_text("Pack creation cancelled.")
    context.user_data.pop('newpack_title', None)
    context.user_data.pop('newpack_sticker_data', None)
    return ConversationHandler.END

async def newpack_receive_title(update: Update, context: ContextTypes.DEFAULT_TYPE):
    title = update.message.text.strip()
    if not title or len(title) > 64:
        await update.message.reply_text("Please send a valid title (1–64 characters).")
        return NEWPACK_TITLE

    context.user_data['newpack_title'] = title

    keyboard = [[InlineKeyboardButton("Cancel", callback_data="cancel_newpack")]]
    await update.message.reply_text(
        f"Title set to **{title}**!\n\nNow send me the **first sticker** for this pack, or send any **image/photo** and I'll convert it into your first sticker:",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown"
    )
    return NEWPACK_FIRST_STICKER

async def newpack_receive_first_sticker(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get('newpack_title'):
        await update.message.reply_text("Session expired. Please start again with /newpack.")
        return ConversationHandler.END

    status_msg = await update.message.reply_text("Preparing your sticker... ⏳")

    try:
        if update.message.sticker:
            sticker = update.message.sticker
            sticker_format = "animated" if sticker.is_animated else ("video" if sticker.is_video else "static")
            context.user_data['newpack_sticker_data'] = {
                'type': 'file_id',
                'payload': sticker.file_id,
                'format': sticker_format,
                'default_emojis': [sticker.emoji or "👍"]
            }

        elif update.message.photo or (update.message.document and update.message.document.mime_type and update.message.document.mime_type.startswith('image/')):
            if update.message.photo:
                file = await update.message.photo[-1].get_file()
            else:
                file = await update.message.document.get_file()

            file_bytes = await file.download_as_bytearray()
            img = Image.open(BytesIO(file_bytes)).convert("RGBA")

            width, height = img.size
            if width > height:
                new_width = 512
                new_height = int(512 * (height / width))
            else:
                new_height = 512
                new_width = int(512 * (width / height))

            img = img.resize((new_width, new_height), Image.Resampling.LANCZOS)

            out_io = BytesIO()
            img.save(out_io, format="WEBP")

            context.user_data['newpack_sticker_data'] = {
                'type': 'bytes',
                'payload': out_io.getvalue(),
                'format': 'static',
                'default_emojis': ["👍"]
            }

        else:
            await status_msg.delete()
            await update.message.reply_text("Please send a valid sticker or an image file (JPG/PNG).")
            return NEWPACK_FIRST_STICKER

        await status_msg.delete()

        default_preview = "".join(context.user_data['newpack_sticker_data']['default_emojis'])
        keyboard = [
            [InlineKeyboardButton(f"Use Default ({default_preview})", callback_data="skip_newpack_emoji")],
            [InlineKeyboardButton("Cancel", callback_data="cancel_newpack")]
        ]
        await update.message.reply_text(
            "Got it! Now send one or more **emojis** to assign to this sticker (e.g. `😂 🔥`), or tap below (or send /skip) to use the default:",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="Markdown"
        )
        return NEWPACK_EMOJI

    except Exception as e:
        logger.error(f"Error preparing sticker for new pack: {e}")
        await status_msg.edit_text(f"Failed to process sticker/image. Error: {e}")
        return ConversationHandler.END

async def newpack_receive_emoji(update: Update, context: ContextTypes.DEFAULT_TYPE):
    title = context.user_data.get('newpack_title')
    sticker_data = context.user_data.get('newpack_sticker_data')

    if not title or not sticker_data:
        if update.callback_query:
            await update.callback_query.answer()
            await update.callback_query.edit_message_text("Session expired. Please start again with /newpack.")
        else:
            await update.message.reply_text("Session expired. Please start again with /newpack.")
        return ConversationHandler.END

    # Determine emoji list from callback skip, /skip command, or user message
    if update.callback_query:
        await update.callback_query.answer()
        emojis = sticker_data['default_emojis']
        status_msg = await update.callback_query.edit_message_text("Creating your new sticker pack... ⏳")
    elif update.message and update.message.text and update.message.text.strip().startswith('/skip'):
        emojis = sticker_data['default_emojis']
        status_msg = await update.message.reply_text("Creating your new sticker pack... ⏳")
    else:
        emojis = [c for c in update.message.text if not c.isspace()]
        if not emojis:
            await update.message.reply_text("No valid emojis found. Please send at least one emoji (e.g. `😎`).", parse_mode="Markdown")
            return NEWPACK_EMOJI
        status_msg = await update.message.reply_text("Creating your new sticker pack... ⏳")

    try:
        bot_info = await context.bot.get_me()
        random_string = ''.join(random.choices(string.ascii_lowercase + string.digits, k=5))
        new_pack_name = f"pack_{update.effective_user.id}_{random_string}_by_{bot_info.username}"

        if sticker_data['type'] == 'file_id':
            sticker_input = sticker_data['payload']
        else:
            sticker_input = BytesIO(sticker_data['payload'])
            sticker_input.name = "sticker.webp"

        input_sticker = InputSticker(sticker_input, emojis, format=sticker_data['format'])

        await context.bot.create_new_sticker_set(
            user_id=update.effective_user.id,
            name=new_pack_name,
            title=title,
            stickers=[input_sticker],
            sticker_type="regular",
            read_timeout=120,
            write_timeout=120,
            connect_timeout=120
        )

        add_user_pack(update.effective_user.id, new_pack_name)

        keyboard = [[InlineKeyboardButton("Open Pack", url=f"https://t.me/addstickers/{new_pack_name}")]]
        await status_msg.delete()
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text=(
                f"✅ New pack **{title}** created!\n"
                f"Emoji(s): {''.join(emojis)}\n"
                f"Link: t.me/addstickers/{new_pack_name}\n\n"
                f"You can add more stickers to it anytime using /addsticker."
            ),
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="Markdown"
        )

    except Exception as e:
        logger.error(f"Error creating new pack: {e}")
        await status_msg.edit_text(f"Failed to create pack. Error: {e}")

    context.user_data.pop('newpack_title', None)
    context.user_data.pop('newpack_sticker_data', None)
    return ConversationHandler.END

# --- ADMIN BROADCAST ---
async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return  # Silently ignore non-admins

    # Extract message text after /broadcast (supports newlines/formatting)
    raw_text = update.message.text or ""
    parts = raw_text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await update.message.reply_text(
            "Usage:\n`/broadcast Your update message here...`",
            parse_mode="Markdown"
        )
        return

    broadcast_text = parts[1].strip()
    user_ids = get_all_unique_users()

    if not user_ids:
        await update.message.reply_text("No users found to broadcast to.")
        return

    status_msg = await update.message.reply_text(f"📢 Broadcasting to {len(user_ids)} users... ⏳")

    sent = 0
    failed = 0

    for uid in user_ids:
        try:
            await context.bot.send_message(
                chat_id=int(uid),
                text=broadcast_text,
                parse_mode="Markdown"
            )
            sent += 1
        except Forbidden:
            # User blocked the bot
            failed += 1
        except RetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
            try:
                await context.bot.send_message(
                    chat_id=int(uid),
                    text=broadcast_text,
                    parse_mode="Markdown"
                )
                sent += 1
            except Exception:
                failed += 1
        except Exception as e:
            logger.warning(f"Broadcast failed for {uid}: {e}")
            failed += 1

        await asyncio.sleep(0.05)  # ~20 msgs/sec to stay safely under Telegram limits

    await status_msg.edit_text(
        f"✅ **Broadcast Complete!**\n\n"
        f"• Delivered: `{sent}`\n"
        f"• Failed/Blocked: `{failed}`",
        parse_mode="Markdown"
    )

# --- ADMIN BACKUP & STATS ---
async def backup_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not BACKUP_CHANNEL_ID:
        await update.message.reply_text("BACKUP_CHANNEL_ID is not configured.")
        return

    status_msg = await update.message.reply_text("⏳ Pushing backup to Telegram...")
    ok = await push_backup_to_telegram(context.bot)
    if ok:
        await status_msg.edit_text("✅ Backup pushed and pinned successfully.")
    else:
        await status_msg.edit_text("❌ Backup failed. Check logs for details.")

async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    total_users = len(get_all_unique_users())
    packs = load_user_packs()
    total_packs = sum(len(v) for v in packs.values())
    logs = load_user_logs()
    recent = list(reversed(logs[-10:]))

    lines = [
        f"<b>📊 Bot Stats</b> (<code>{html.escape(now_ist_str())}</code>)",
        f"• Total Unique Users: <code>{total_users}</code>",
        f"• Total Packs Created: <code>{total_packs}</code>",
        f"• Total Logged Events: <code>{len(logs)}</code>",
        "",
        "<b>🕒 Last 10 Actions:</b>",
    ]
    if not recent:
        lines.append("<i>No activity logged yet.</i>")
    else:
        for entry in recent:
            ts = html.escape(format_to_ist(entry.get("timestamp", "")))
            uid = html.escape(str(entry.get("user_id", "")))
            uname = entry.get("username", "")
            who = f"@{html.escape(uname)}" if uname else f"<code>{uid}</code>"
            act = html.escape(entry.get("action", ""))
            det = entry.get("details", "")
            det_str = f" — <i>{html.escape(det)}</i>" if det else ""
            lines.append(f"• <code>{ts}</code> | {who}: <code>{act}</code>{det_str}")

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")

async def post_init(application):
    global _backup_bot
    _backup_bot = application.bot

    await restore_backup_from_telegram(application.bot)
    public_commands = [
        BotCommand("start", "Start the bot and open the main menu"),
        BotCommand("help", "Show all available commands"),
        BotCommand("newpack", "Create a new sticker pack"),
        BotCommand("clonepack", "Clone an existing sticker pack"),
        BotCommand("mix", "Mix stickers into a custom pack"),
        BotCommand("vault", "Manage your created sticker packs"),
        BotCommand("makesticker", "Convert an image/photo to a sticker"),
        BotCommand("addsticker", "Add a sticker to an existing pack"),
        BotCommand("delsticker", "Remove a sticker from a pack"),
        BotCommand("delpack", "Delete one of your sticker packs"),
        BotCommand("setpackicon", "Set a custom icon for a pack"),
        BotCommand("renamepack", "Rename an existing sticker pack"),
        BotCommand("editsticker", "Edit emojis assigned to a sticker"),
        BotCommand("mergepacks", "Merge two packs into a new pack"),
        BotCommand("appendpack", "Append stickers from one pack to another"),
        BotCommand("towhatsapp", "Export a pack for WhatsApp"),
        BotCommand("lang", "Change bot language"),
        BotCommand("about", "Learn more about this bot"),
        BotCommand("abort", "Cancel the current operation"),
    ]

    # Set default menu for all regular users (no /broadcast)
    await application.bot.set_my_commands(
        commands=public_commands,
        scope=BotCommandScopeDefault()
    )

    # Set menu for admin chat only (includes /broadcast, /backup, /stats)
    if ADMIN_ID:
        admin_commands = public_commands + [
            BotCommand("broadcast", "Send an update message to all users"),
            BotCommand("backup", "Force immediate backup to channel"),
            BotCommand("stats", "View bot stats and recent user actions"),
        ]
        try:
            await application.bot.set_my_commands(
                commands=admin_commands,
                scope=BotCommandScopeChat(chat_id=ADMIN_ID)
            )
        except Exception as e:
            logger.warning(f"Could not set admin scoped commands: {e}")

if __name__ == '__main__':
    if not BOT_TOKEN:
        logger.error("BOT_TOKEN is missing! Please set it in a .env file.")
        exit(1)
        
    application = ApplicationBuilder().token(BOT_TOKEN).post_init(post_init).read_timeout(60).write_timeout(60).connect_timeout(60).pool_timeout(60).build()
    
    start_handler = CommandHandler('start', start_command)
    help_handler = CommandHandler('help', help_command)
    
    clonepack_handler = ConversationHandler(
        entry_points=[
            CommandHandler('clonepack', clonepack_start),
            CallbackQueryHandler(clonepack_start, pattern='^clonepack_start$')
        ],
        states={
            WAITING_FOR_STICKER: [
                MessageHandler(filters.Sticker.ALL | (filters.TEXT & ~filters.COMMAND), clonepack_receive_sticker),
                CallbackQueryHandler(cancel_clone_callback, pattern='^cancel_clone$')
            ]
        },
        fallbacks=[CommandHandler('abort', abort_command)]
    )
    
    mix_handler = ConversationHandler(
        entry_points=[
            CommandHandler('mix', mix_start),
            CallbackQueryHandler(mix_start, pattern='^mix_start$')
        ],
        states={
            COLLECTING_MIX_STICKERS: [
                MessageHandler(filters.Sticker.ALL, mix_receive_sticker),
                CommandHandler('done', mix_finish),
                CallbackQueryHandler(mix_finish, pattern='^finish_mix$'),
                CallbackQueryHandler(cancel_mix_callback, pattern='^cancel_mix$')
            ]
        },
        fallbacks=[CommandHandler('abort', abort_command)]
    )
    
    application.add_handler(TypeHandler(Update, track_activity_middleware), group=-1)
    application.add_handler(start_handler)
    application.add_handler(help_handler)
    application.add_handler(CommandHandler('vault', vault_command))
    application.add_handler(CommandHandler('about', about_command))
    application.add_handler(CommandHandler('lang', lang_command))
    application.add_handler(CommandHandler('broadcast', broadcast_command))
    application.add_handler(CommandHandler('backup', backup_command))
    application.add_handler(CommandHandler('stats', stats_command))
    application.add_handler(CallbackQueryHandler(menu_callback, pattern='^(menu_|setlang_)'))
    application.add_handler(clonepack_handler)
    application.add_handler(mix_handler)
    
    # New management handlers
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler('addsticker', addsticker_start)],
        states={
            ADD_STICKER_NEW: [MessageHandler(filters.Sticker.ALL, addsticker_receive_new)],
            ADD_STICKER_TARGET: [MessageHandler(filters.Sticker.ALL, addsticker_receive_target)]
        },
        fallbacks=[CommandHandler('abort', abort_command)]
    ))
    
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler('delpack', delpack_start)],
        states={
            DEL_PACK_TARGET: [CallbackQueryHandler(delpack_receive, pattern='^(delpack_|cancel_delpack)')],
            DEL_PACK_CONFIRM: [CallbackQueryHandler(delpack_confirm, pattern='^(confirm_delete|cancel_delpack|back_to_delpack)$')]
        },
        fallbacks=[CommandHandler('abort', abort_command)]
    ))
    
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler('delsticker', delsticker_start)],
        states={
            DEL_STICKER_TARGET: [MessageHandler(filters.Sticker.ALL, delsticker_receive)]
        },
        fallbacks=[CommandHandler('abort', abort_command)]
    ))
    
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler('setpackicon', setpackicon_start)],
        states={
            SETPACKICON_TARGET: [CallbackQueryHandler(setpackicon_receive_pack, pattern='^(seticon_|cancel_icon)')],
            SETPACKICON_ICON: [MessageHandler(filters.Sticker.ALL, setpackicon_receive_icon)]
        },
        fallbacks=[CommandHandler('abort', abort_command)]
    ))
    
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler('renamepack', renamepack_start)],
        states={
            RENAMEPACK_TARGET: [CallbackQueryHandler(renamepack_receive_pack, pattern='^(rename_|cancel_rename)')],
            RENAMEPACK_TITLE: [MessageHandler(filters.TEXT & ~filters.COMMAND, renamepack_receive_title)]
        },
        fallbacks=[CommandHandler('abort', abort_command)]
    ))
    
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler('editsticker', editsticker_start)],
        states={
            EDITSTICKER_TARGET: [MessageHandler(filters.Sticker.ALL, editsticker_receive_sticker)],
            EDITSTICKER_EMOJI: [MessageHandler(filters.TEXT & ~filters.COMMAND, editsticker_receive_emoji)]
        },
        fallbacks=[CommandHandler('abort', abort_command)]
    ))
    
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler('makesticker', makesticker_start)],
        states={
            MAKESTICKER_PHOTO: [MessageHandler(filters.PHOTO | filters.Document.IMAGE, makesticker_receive)]
        },
        fallbacks=[CommandHandler('abort', abort_command)]
    ))
    
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler('towhatsapp', towhatsapp_start)],
        states={
            TOWHATSAPP_TARGET: [MessageHandler(filters.Sticker.ALL, towhatsapp_receive)]
        },
        fallbacks=[CommandHandler('abort', abort_command)]
    ))
    
    

    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler('mergepacks', mergepacks_start)],
        states={
            MERGEPACK_PACK1: [MessageHandler(filters.Sticker.ALL, mergepacks_receive_first)],
            MERGEPACK_PACK2: [MessageHandler(filters.Sticker.ALL, mergepacks_receive_second)],
            MERGEPACK_CONFIRM_PARTIAL: [CallbackQueryHandler(mergepacks_confirm_partial, pattern='^(merge_partial|cancel_merge_partial)$')]
        },
        fallbacks=[CommandHandler('abort', abort_command)]
    ))


    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler('appendpack', appendpack_start)],
        states={
            APPENDPACK_DEST: [MessageHandler(filters.Sticker.ALL, appendpack_receive_dest)],
            APPENDPACK_SRC: [MessageHandler(filters.Sticker.ALL, appendpack_receive_src)],
            APPENDPACK_CONFIRM_PARTIAL: [CallbackQueryHandler(appendpack_confirm_partial, pattern='^(append_partial|cancel_append_partial)$')]
        },
        fallbacks=[CommandHandler('abort', abort_command)]
    ))

    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler('newpack', newpack_start)],
        states={
            NEWPACK_TITLE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, newpack_receive_title),
                CallbackQueryHandler(cancel_newpack_callback, pattern='^cancel_newpack$')
            ],
            NEWPACK_FIRST_STICKER: [
                MessageHandler(filters.Sticker.ALL | filters.PHOTO | filters.Document.IMAGE, newpack_receive_first_sticker),
                CallbackQueryHandler(cancel_newpack_callback, pattern='^cancel_newpack$')
            ],
            NEWPACK_EMOJI: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, newpack_receive_emoji),
                CommandHandler('skip', newpack_receive_emoji),
                CallbackQueryHandler(newpack_receive_emoji, pattern='^skip_newpack_emoji$'),
                CallbackQueryHandler(cancel_newpack_callback, pattern='^cancel_newpack$')
            ]
        },
        fallbacks=[CommandHandler('abort', abort_command)]
    ))


    application.add_handler(CommandHandler('abort', abort_command))
    
    # --- RENDER FREE TIER HACK ---
    # Render requires web services to bind to a port, otherwise it kills the process.
    class DummyHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-type', 'text/plain')
            self.end_headers()
            self.wfile.write(b"Sticker Bot is running!")

    def start_dummy_server():
        port = int(os.environ.get("PORT", 8080))
        server = HTTPServer(('0.0.0.0', port), DummyHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        logger.info(f"Dummy web server listening on port {port}")

    start_dummy_server()
    # -----------------------------
    
    logger.info("Bot is starting...")
    application.run_polling()
