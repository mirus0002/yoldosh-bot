import asyncio
import hmac
import html
import logging
import os
import re
import sqlite3
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

# ==============================================================================
# 1. КОНФИГУРАЦИЯ И ПЕРЕМЕННЫЕ ОКРУЖЕНИЯ
# ==============================================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
logger = logging.getLogger("yoldosh_taxi")

BOT_TOKEN = os.getenv("8958743093:AAHxZZymHRxFjXp2xEQcnw_bMzqOiOIFov0", "").strip()
ADMIN_ID = int(os.getenv("7543501900", "0").strip() or "0")
ADMIN_PASSWORD = os.getenv("2009mmmm", "").strip()
DB_PATH = os.getenv("DB_PATH", "yoldosh_taxi_production.db").strip()
PORT = int(os.getenv("PORT", "8080").strip() or "8080")

COMMISSION_PERCENT = float(os.getenv("COMMISSION_PERCENT", "10.0").strip() or "10.0")
MIN_BALANCE_TO_ACCEPT = float(os.getenv("MIN_BALANCE_TO_ACCEPT", "0.0").strip() or "0.0")
PENDING_ORDER_TIMEOUT_SEC = 30 * 60
BACKUP_INTERVAL_SEC = 6 * 60 * 60
ADMIN_SESSION_TTL_SEC = 12 * 60 * 60
ADMIN_MAX_FAILED_ATTEMPTS = 3
ADMIN_LOCKOUT_SEC = 10 * 60

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN не задан в переменных окружения.")

# Состояние безопасности админки в памяти процесса
admin_sessions: dict[int, float] = {}
admin_failed_attempts: dict[int, list[float]] = {}

# ==============================================================================
# 2. ПЕРЕВОДЫ И ТЕКСТЫ (RU / UZ / EN)
# ==============================================================================

TEXTS: dict[str, dict[str, str]] = {
    "ru": {
        "choose_lang": "Выберите язык / Tilni tanlang / Choose language:",
        "lang_updated": "Язык изменён на русский.",
        "cancelled": "Действие отменено. Вы вернулись в главное меню.",
        "nothing_to_cancel": "Нет активного действия для отмены.",
        "send_text_please": "Пожалуйста, отправьте текстовое сообщение (не стикер, фото или файл).",
        "send_number_please": "Введите корректное положительное число (например, 25000).",
        "welcome_passenger": (
            "🚖 <b>Yo'ldosh Taxi</b> — удобный сервис поездок.\n"
            "Выберите нужное действие в меню ниже:"
        ),
        "welcome_driver": (
            "🚖 <b>Yo'ldosh Taxi</b> — режим водителя.\n"
            "Баланс: <b>{balance:,.0f} сум</b> | Верификация: <b>{verified_label}</b>"
        ),
        "verified_yes": "подтверждена ✅",
        "verified_no": "не пройдена ❌",
        "btn_order_taxi": "🚕 Заказать такси",
        "btn_order_later": "🕒 Заказать на потом",
        "btn_active_trip": "📍 Активная поездка",
        "btn_my_orders": "📜 Мои поездки",
        "btn_profile": "👤 Мой профиль",
        "btn_support": "💬 Поддержка",
        "btn_become_driver": "🚖 Стать водителем",
        "btn_switch_passenger": "👤 Режим пассажира",
        "btn_free_orders": "📋 Свободные заказы",
        "btn_topup": "💳 Пополнить баланс",
        "btn_change_lang": "🌐 Язык",
        "btn_delete_profile": "❌ Удалить профиль",
        "btn_skip_comment": "⏭ Без комментария",
        "btn_skip_promo": "⏭ Без промокода",
        "btn_cancel_action": "❌ Отменить",
        "ask_reg_name": "Введите ваше имя и фамилию:",
        "ask_reg_phone": "Введите номер телефона (например, +998901234567):",
        "bad_phone": "Номер телефона выглядит некорректно. Введите номер в формате +998901234567:",
        "ask_reg_age": "Введите ваш возраст (числом):",
        "bad_age": "Введите корректный возраст (от 14 до 100).",
        "reg_done": "Регистрация завершена ✅",
        "ask_pickup": "Откуда вас забрать? (укажите район, улицу или ориентир):",
        "ask_destination": "Куда едем? (укажите адрес или точку назначения):",
        "ask_schedule_time": "На какое время и дату нужен заказ? (например, завтра в 09:30):",
        "ask_comment": "Добавьте комментарий для водителя или нажмите «Без комментария»:",
        "ask_promo": "Введите промокод (если есть) или нажмите «Без промокода»:",
        "promo_applied": "Промокод <b>{code}</b> применён! Скидка: <b>{discount}%</b>.",
        "promo_invalid": "Промокод не найден, неактивен или уже использован вами. Попыток осталось: {left}.",
        "promo_attempts_exhausted": "Лимит попыток ввода промокода исчерпан. Продолжаем без промокода.",
        "order_created": (
            "✅ <b>Заказ #{order_id} создан!</b>\n"
            "Откуда: <b>{pickup}</b>\n"
            "Куда: <b>{destination}</b>\n"
            "{schedule_line}"
            "{promo_line}"
            "{comment_line}\n"
            "Ищем свободного водителя..."
        ),
        "order_cancelled_by_passenger": "Заказ #{order_id} отменён.",
        "order_cancel_confirm": (
            "Водитель уже принял заказ #{order_id}. Вы уверены, что хотите отменить поездку?"
        ),
        "btn_confirm_cancel": "✅ Да, отменить заказ",
        "btn_keep_order": "↩️ Оставить заказ",
        "active_order_exists": (
            "У вас уже есть активный заказ #{order_id} (статус: <b>{status}</b>). "
            "Завершите или отмените его перед новым действием."
        ),
        "no_active_trip": "У вас сейчас нет активных поездок.",
        "active_trip_passenger": (
            "📍 <b>Активный заказ #{order_id}</b>\n"
            "Статус: <b>{status}</b>\n"
            "Откуда: <b>{pickup}</b>\n"
            "Куда: <b>{destination}</b>\n"
            "{driver_line}"
        ),
        "active_trip_driver": (
            "📍 <b>Активная поездка #{order_id}</b>\n"
            "Статус: <b>{status}</b>\n"
            "Пассажир: <b>{passenger_name}</b> ({passenger_phone})\n"
            "Откуда: <b>{pickup}</b>\n"
            "Куда: <b>{destination}</b>\n"
            "{promo_line}"
        ),
        "btn_passenger_cancel": "❌ Отменить заказ",
        "btn_sos": "🚨 ТРЕВОГА (SOS)",
        "ask_sos": "Опишите ситуацию для экстренного сигнала SOS (или отправьте «Отмена»):",
        "sos_sent": "Сигнал SOS отправлен администратору.",
        "ask_support": "Напишите ваше сообщение в поддержку:",
        "support_sent": "Ваше сообщение отправлено в поддержку. Мы скоро ответим.",
        "driver_not_verified": (
            "Ваш аккаунт водителя ещё не прошёл верификацию. "
            "Отправьте фото водительского удостоверения / техпаспорта для проверки."
        ),
        "ask_verif_photo": "Отправьте фото документа для верификации водителя:",
        "verif_sent": "Документ отправлен администратору на проверку. Ожидайте подтверждения.",
        "driver_low_balance": (
            "Недостаточно средств на балансе для взятия заказов. "
            "Текущий баланс: <b>{balance:,.0f} сум</b> (минимум: <b>{min_bal:,.0f} сум</b>)."
        ),
        "no_free_orders": "Сейчас нет свободных заказов. Попробуйте чуть позже.",
        "free_order_card": (
            "🚖 <b>Заказ #{order_id}</b>\n"
            "Откуда: <b>{pickup}</b>\n"
            "Куда: <b>{destination}</b>\n"
            "{schedule_line}"
            "{promo_line}"
            "{comment_line}"
        ),
        "btn_accept_order": "✅ Взять заказ #{order_id}",
        "order_taken_by_other": "Этот заказ уже взят другим водителем или отменён.",
        "cannot_take_own_order": "Вы не можете принять свой собственный заказ.",
        "order_accepted_driver": (
            "Вы приняли заказ #{order_id}!\n"
            "Пассажир: <b>{passenger_name}</b> ({passenger_phone})\n"
            "Откуда: <b>{pickup}</b>\n"
            "Куда: <b>{destination}</b>"
        ),
        "order_accepted_passenger": (
            "🚕 Водитель найден! Заказ #{order_id} принят.\n"
            "Водитель: <b>{driver_name}</b> ({driver_phone})"
        ),
        "btn_start_trip": "🚕 Начать поездку",
        "btn_finish_trip": "🏁 Завершить поездку",
        "btn_release_order": "↩️ Отказаться от заказа",
        "trip_started": "Поездка #{order_id} началась. Счастливого пути!",
        "order_released_driver": "Вы отказались от заказа #{order_id}. Заказ возвращён в поиск.",
        "order_released_passenger": "Водитель отказался от заказа #{order_id}. Снова ищем водителя.",
        "ask_final_price": (
            "Введите итоговую стоимость поездки в сумах (числом).\n"
            "{promo_hint}"
        ),
        "trip_completed_driver": (
            "✅ Поездка #{order_id} завершена!\n"
            "Сумма поездки: <b>{price:,.0f} сум</b>\n"
            "Комиссия сервиса ({comm_pct:.1f}%): <b>-{commission:,.0f} сум</b>\n"
            "Ваш баланс: <b>{balance:,.0f} сум</b>\n"
            "{low_bal_warning}"
        ),
        "trip_completed_passenger": (
            "✅ Поездка #{order_id} завершена!\n"
            "Итоговая сумма: <b>{price:,.0f} сум</b>.\n"
            "Спасибо, что выбрали Yo'ldosh Taxi!"
        ),
        "ask_topup_amount": "На какую сумму (в сумах) вы хотите пополнить баланс?",
        "ask_topup_receipt": "Отправьте фото или скриншот чека об оплате:",
        "topup_sent": "Заявка на пополнение ({amount:,.0f} сум) и чек отправлены администратору.",
        "profile_info": (
            "👤 <b>Ваш профиль</b>\n"
            "ID: <code>{user_id}</code>\n"
            "Имя: <b>{full_name}</b>\n"
            "Телефон: <b>{phone}</b>\n"
            "Возраст: <b>{age}</b>\n"
            "Роль: <b>{role}</b>\n"
            "Баланс: <b>{balance:,.0f} сум</b>"
        ),
        "my_orders_empty": "У вас пока нет поездок.",
        "delete_confirm_ask": (
            "⚠️ Вы уверены, что хотите удалить свой профиль? "
            "Личные данные будут удалены, но история завершённых поездок сохранится."
        ),
        "btn_confirm_delete": "🗑 Да, удалить профиль",
        "profile_deleted": "Ваш профиль удалён. Для нового входа нажмите /start.",
        "delete_blocked_active_order": "Нельзя удалить профиль, пока есть активный заказ.",
        "role_switch_blocked_order": "Сначала завершите или отмените текущую активную поездку.",
    },
    "uz": {
        "choose_lang": "Tilni tanlang / Выберите язык / Choose language:",
        "lang_updated": "Til o'zbek tiliga o'zgartirildi.",
        "cancelled": "Amal bekor qilindi. Asosiy menyuga qaytdingiz.",
        "nothing_to_cancel": "Bekor qilinadigan faol amal yo'q.",
        "send_text_please": "Iltimos, matnli xabar yuboring (stiker, rasm yoki fayl emas).",
        "send_number_please": "To'g'ri musbat son kiriting (masalan, 25000).",
        "welcome_passenger": (
            "🚖 <b>Yo'ldosh Taxi</b> — qulay safarlar xizmati.\n"
            "Quyidagi menyudan kerakli amalni tanlang:"
        ),
        "welcome_driver": (
            "🚖 <b>Yo'ldosh Taxi</b> — haydovchi rejimi.\n"
            "Balans: <b>{balance:,.0f} so'm</b> | Tasdiqlash: <b>{verified_label}</b>"
        ),
        "verified_yes": "tasdiqlangan ✅",
        "verified_no": "tasdiqlanmagan ❌",
        "btn_order_taxi": "🚕 Taksi chaqirish",
        "btn_order_later": "🕒 Keyinga buyurtma",
        "btn_active_trip": "📍 Faol safar",
        "btn_my_orders": "📜 Safarlarim",
        "btn_profile": "👤 Profilim",
        "btn_support": "💬 Qo'llab-quvvatlash",
        "btn_become_driver": "🚖 Haydovchi bo'lish",
        "btn_switch_passenger": "👤 Yo'lovchi rejimi",
        "btn_free_orders": "📋 Bo'sh buyurtmalar",
        "btn_topup": "💳 Balansni to'ldirish",
        "btn_change_lang": "🌐 Til",
        "btn_delete_profile": "❌ Profilni o'chirish",
        "btn_skip_comment": "⏭ Izohsiz",
        "btn_skip_promo": "⏭ Promokodsiz",
        "btn_cancel_action": "❌ Bekor qilish",
        "ask_reg_name": "Ism va familiyangizni kiriting:",
        "ask_reg_phone": "Telefon raqamingizni kiriting (masalan, +998901234567):",
        "bad_phone": "Telefon raqami noto'g'ri. +998901234567 formatida kiriting:",
        "ask_reg_age": "Yoshingizni kiriting (son bilan):",
        "bad_age": "To'g'ri yosh kiriting (14 dan 100 gacha).",
        "reg_done": "Ro'yxatdan o'tish yakunlandi ✅",
        "ask_pickup": "Qayerdan olib ketish kerak? (tuman, ko'cha yoki mo'ljal):",
        "ask_destination": "Qayerga boramiz? (manzil yoki nuqta):",
        "ask_schedule_time": "Buyurtma qaysi vaqtga kerak? (masalan, ertaga 09:30):",
        "ask_comment": "Haydovchi uchun izoh yozing yoki «Izohsiz» tugmasini bosing:",
        "ask_promo": "Promokod kiriting (bo'lsa) yoki «Promokodsiz» tugmasini bosing:",
        "promo_applied": "<b>{code}</b> promokodi qo'llandi! Chegirma: <b>{discount}%</b>.",
        "promo_invalid": "Promokod topilmadi, faol emas yoki siz ishlatgansiz. Qolgan urinishlar: {left}.",
        "promo_attempts_exhausted": "Promokod kiritish urinishlari tugadi. Promokodsiz davom etamiz.",
        "order_created": (
            "✅ <b>#{order_id} buyurtma yaratildi!</b>\n"
            "Qayerdan: <b>{pickup}</b>\n"
            "Qayerga: <b>{destination}</b>\n"
            "{schedule_line}"
            "{promo_line}"
            "{comment_line}\n"
            "Bo'sh haydovchi qidirilmoqda..."
        ),
        "order_cancelled_by_passenger": "#{order_id} buyurtma bekor qilindi.",
        "order_cancel_confirm": (
            "Haydovchi #{order_id} buyurtmani qabul qilgan. Safarni rostdan ham bekor qilasizmi?"
        ),
        "btn_confirm_cancel": "✅ Ha, bekor qilish",
        "btn_keep_order": "↩️ Qoldirish",
        "active_order_exists": (
            "Sizda faol #{order_id} buyurtma bor (holati: <b>{status}</b>). "
            "Yangi amaldan oldin uni yakunlang yoki bekor qiling."
        ),
        "no_active_trip": "Sizda hozir faol safar yo'q.",
        "active_trip_passenger": (
            "📍 <b>Faol buyurtma #{order_id}</b>\n"
            "Holati: <b>{status}</b>\n"
            "Qayerdan: <b>{pickup}</b>\n"
            "Qayerga: <b>{destination}</b>\n"
            "{driver_line}"
        ),
        "active_trip_driver": (
            "📍 <b>Faol safar #{order_id}</b>\n"
            "Holati: <b>{status}</b>\n"
            "Yo'lovchi: <b>{passenger_name}</b> ({passenger_phone})\n"
            "Qayerdan: <b>{pickup}</b>\n"
            "Qayerga: <b>{destination}</b>\n"
            "{promo_line}"
        ),
        "btn_passenger_cancel": "❌ Buyurtmani bekor qilish",
        "btn_sos": "🚨 YORDAM (SOS)",
        "ask_sos": "SOS signali uchun vaziyatni qisqacha yozing:",
        "sos_sent": "SOS signali administratorga yuborildi.",
        "ask_support": "Qo'llab-quvvatlash xizmatiga xabaringizni yozing:",
        "support_sent": "Xabaringiz yuborildi. Tez orada javob beramiz.",
        "driver_not_verified": (
            "Haydovchi profilingiz hali tasdiqlanmagan. "
            "Tekshiruv uchun guvohnoma yoki texnik pasport rasmini yuboring."
        ),
        "ask_verif_photo": "Haydovchini tasdiqlash uchun hujjat rasmini yuboring:",
        "verif_sent": "Hujjat tekshirish uchun administratorga yuborildi.",
        "driver_low_balance": (
            "Buyurtma olish uchun balansda mablag' yetarli emas. "
            "Joriy balans: <b>{balance:,.0f} so'm</b> (minimum: <b>{min_bal:,.0f} so'm</b>)."
        ),
        "no_free_orders": "Hozircha bo'sh buyurtmalar yo'q.",
        "free_order_card": (
            "🚖 <b>Buyurtma #{order_id}</b>\n"
            "Qayerdan: <b>{pickup}</b>\n"
            "Qayerga: <b>{destination}</b>\n"
            "{schedule_line}"
            "{promo_line}"
            "{comment_line}"
        ),
        "btn_accept_order": "✅ Buyurtmani olish #{order_id}",
        "order_taken_by_other": "Bu buyurtmani boshqa haydovchi olgan yoki bekor qilingan.",
        "cannot_take_own_order": "O'zingiz yaratgan buyurtmani ola olmaysiz.",
        "order_accepted_driver": (
            "#{order_id} buyurtmani qabul qildingiz!\n"
            "Yo'lovchi: <b>{passenger_name}</b> ({passenger_phone})\n"
            "Qayerdan: <b>{pickup}</b>\n"
            "Qayerga: <b>{destination}</b>"
        ),
        "order_accepted_passenger": (
            "🚕 Haydovchi topildi! #{order_id} buyurtma qabul qilindi.\n"
            "Haydovchi: <b>{driver_name}</b> ({driver_phone})"
        ),
        "btn_start_trip": "🚕 Safarni boshlash",
        "btn_finish_trip": "🏁 Safarni yakunlash",
        "btn_release_order": "↩️ Buyurtmadan voz kechish",
        "trip_started": "#{order_id} safar boshlandi. Oq yo'l!",
        "order_released_driver": "#{order_id} buyurtmadan voz kechdingiz. Buyurtma qidiruvga qaytdi.",
        "order_released_passenger": "Haydovchi #{order_id} buyurtmadan voz kechdi. Boshqa haydovchi qidirilmoqda.",
        "ask_final_price": (
            "Safarning yakuniy narxini so'mda kiriting (son bilan).\n"
            "{promo_hint}"
        ),
        "trip_completed_driver": (
            "✅ #{order_id} safar yakunlandi!\n"
            "Safar narxi: <b>{price:,.0f} so'm</b>\n"
            "Xizmat komissiyasi ({comm_pct:.1f}%): <b>-{commission:,.0f} so'm</b>\n"
            "Balansingiz: <b>{balance:,.0f} so'm</b>\n"
            "{low_bal_warning}"
        ),
        "trip_completed_passenger": (
            "✅ #{order_id} safar yakunlandi!\n"
            "Yakuniy summa: <b>{price:,.0f} so'm</b>.\n"
            "Yo'ldosh Taxi xizmatidan foydalanganingiz uchun rahmat!"
        ),
        "ask_topup_amount": "Balansni qancha summaga (so'mda) to'ldirmoqchisiz?",
        "ask_topup_receipt": "To'lov cheki rasmi yoki skrinshotini yuboring:",
        "topup_sent": "To'ldirish so'rovi ({amount:,.0f} so'm) va chek administratorga yuborildi.",
        "profile_info": (
            "👤 <b>Profilingiz</b>\n"
            "ID: <code>{user_id}</code>\n"
            "Ism: <b>{full_name}</b>\n"
            "Telefon: <b>{phone}</b>\n"
            "Yosh: <b>{age}</b>\n"
            "Rol: <b>{role}</b>\n"
            "Balans: <b>{balance:,.0f} so'm</b>"
        ),
        "my_orders_empty": "Sizda hali safarlar yo'q.",
        "delete_confirm_ask": (
            "⚠️ Profilingizni rostdan ham o'chirmoqchimisiz? "
            "Shaxsiy ma'lumotlar o'chiriladi, yakunlangan safarlar tarixi saqlanadi."
        ),
        "btn_confirm_delete": "🗑 Ha, profilni o'chirish",
        "profile_deleted": "Profilingiz o'chirildi. Qayta kirish uchun /start bosing.",
        "delete_blocked_active_order": "Faol buyurtma mavjud bo'lganda profilni o'chirib bo'lmaydi.",
        "role_switch_blocked_order": "Avval joriy faol safarni yakunlang yoki bekor qiling.",
    },
    "en": {
        "choose_lang": "Choose language / Выберите язык / Tilni tanlang:",
        "lang_updated": "Language changed to English.",
        "cancelled": "Action cancelled. Returned to the main menu.",
        "nothing_to_cancel": "No active action to cancel.",
        "send_text_please": "Please send a text message (not a sticker, photo, or file).",
        "send_number_please": "Enter a valid positive number (e.g., 25000).",
        "welcome_passenger": (
            "🚖 <b>Yo'ldosh Taxi</b> — reliable ride service.\n"
            "Choose an option from the menu below:"
        ),
        "welcome_driver": (
            "🚖 <b>Yo'ldosh Taxi</b> — driver mode.\n"
            "Balance: <b>{balance:,.0f} UZS</b> | Verification: <b>{verified_label}</b>"
        ),
        "verified_yes": "verified ✅",
        "verified_no": "not verified ❌",
        "btn_order_taxi": "🚕 Order taxi",
        "btn_order_later": "🕒 Schedule ride",
        "btn_active_trip": "📍 Active trip",
        "btn_my_orders": "📜 My trips",
        "btn_profile": "👤 My profile",
        "btn_support": "💬 Support",
        "btn_become_driver": "🚖 Become a driver",
        "btn_switch_passenger": "👤 Passenger mode",
        "btn_free_orders": "📋 Open orders",
        "btn_topup": "💳 Top up balance",
        "btn_change_lang": "🌐 Language",
        "btn_delete_profile": "❌ Delete profile",
        "btn_skip_comment": "⏭ No comment",
        "btn_skip_promo": "⏭ No promo code",
        "btn_cancel_action": "❌ Cancel",
        "ask_reg_name": "Enter your full name:",
        "ask_reg_phone": "Enter your phone number (e.g., +998901234567):",
        "bad_phone": "Invalid phone number format. Enter a number like +998901234567:",
        "ask_reg_age": "Enter your age (number):",
        "bad_age": "Enter a valid age (from 14 to 100).",
        "reg_done": "Registration completed ✅",
        "ask_pickup": "Pickup location (district, street, or landmark):",
        "ask_destination": "Destination address:",
        "ask_schedule_time": "When do you need the ride? (e.g., tomorrow at 09:30):",
        "ask_comment": "Add a note for the driver or tap «No comment»:",
        "ask_promo": "Enter a promo code (if you have one) or tap «No promo code»:",
        "promo_applied": "Promo code <b>{code}</b> applied! Discount: <b>{discount}%</b>.",
        "promo_invalid": "Promo code is invalid, inactive, or already used by you. Attempts left: {left}.",
        "promo_attempts_exhausted": "Promo code attempts exhausted. Continuing without a promo code.",
        "order_created": (
            "✅ <b>Order #{order_id} created!</b>\n"
            "From: <b>{pickup}</b>\n"
            "To: <b>{destination}</b>\n"
            "{schedule_line}"
            "{promo_line}"
            "{comment_line}\n"
            "Searching for an available driver..."
        ),
        "order_cancelled_by_passenger": "Order #{order_id} cancelled.",
        "order_cancel_confirm": (
            "A driver has already accepted order #{order_id}. Are you sure you want to cancel?"
        ),
        "btn_confirm_cancel": "✅ Yes, cancel order",
        "btn_keep_order": "↩️ Keep order",
        "active_order_exists": (
            "You already have an active order #{order_id} (status: <b>{status}</b>). "
            "Complete or cancel it first."
        ),
        "no_active_trip": "You have no active trips right now.",
        "active_trip_passenger": (
            "📍 <b>Active order #{order_id}</b>\n"
            "Status: <b>{status}</b>\n"
            "From: <b>{pickup}</b>\n"
            "To: <b>{destination}</b>\n"
            "{driver_line}"
        ),
        "active_trip_driver": (
            "📍 <b>Active trip #{order_id}</b>\n"
            "Status: <b>{status}</b>\n"
            "Passenger: <b>{passenger_name}</b> ({passenger_phone})\n"
            "From: <b>{pickup}</b>\n"
            "To: <b>{destination}</b>\n"
            "{promo_line}"
        ),
        "btn_passenger_cancel": "❌ Cancel order",
        "btn_sos": "🚨 EMERGENCY (SOS)",
        "ask_sos": "Describe the emergency for the SOS alert:",
        "sos_sent": "SOS alert sent to the administrator.",
        "ask_support": "Write your message to support:",
        "support_sent": "Your message has been sent to support.",
        "driver_not_verified": (
            "Your driver account is not verified yet. "
            "Send a photo of your driver license or vehicle document for review."
        ),
        "ask_verif_photo": "Send a document photo for driver verification:",
        "verif_sent": "Document sent to the administrator for review.",
        "driver_low_balance": (
            "Insufficient balance to accept orders. "
            "Current balance: <b>{balance:,.0f} UZS</b> (minimum: <b>{min_bal:,.0f} UZS</b>)."
        ),
        "no_free_orders": "No open orders at the moment.",
        "free_order_card": (
            "🚖 <b>Order #{order_id}</b>\n"
            "From: <b>{pickup}</b>\n"
            "To: <b>{destination}</b>\n"
            "{schedule_line}"
            "{promo_line}"
            "{comment_line}"
        ),
        "btn_accept_order": "✅ Accept order #{order_id}",
        "order_taken_by_other": "This order has already been taken by another driver or cancelled.",
        "cannot_take_own_order": "You cannot accept your own order.",
        "order_accepted_driver": (
            "You accepted order #{order_id}!\n"
            "Passenger: <b>{passenger_name}</b> ({passenger_phone})\n"
            "From: <b>{pickup}</b>\n"
            "To: <b>{destination}</b>"
        ),
        "order_accepted_passenger": (
            "🚕 Driver found! Order #{order_id} accepted.\n"
            "Driver: <b>{driver_name}</b> ({driver_phone})"
        ),
        "btn_start_trip": "🚕 Start trip",
        "btn_finish_trip": "🏁 Complete trip",
        "btn_release_order": "↩️ Release order",
        "trip_started": "Trip #{order_id} started. Have a safe ride!",
        "order_released_driver": "You released order #{order_id}. Order returned to open orders.",
        "order_released_passenger": "Driver released order #{order_id}. Searching for another driver.",
        "ask_final_price": (
            "Enter the final trip amount in UZS (number).\n"
            "{promo_hint}"
        ),
        "trip_completed_driver": (
            "✅ Trip #{order_id} completed!\n"
            "Trip amount: <b>{price:,.0f} UZS</b>\n"
            "Service fee ({comm_pct:.1f}%): <b>-{commission:,.0f} UZS</b>\n"
            "Your balance: <b>{balance:,.0f} UZS</b>\n"
            "{low_bal_warning}"
        ),
        "trip_completed_passenger": (
            "✅ Trip #{order_id} completed!\n"
            "Total amount: <b>{price:,.0f} UZS</b>.\n"
            "Thank you for riding with Yo'ldosh Taxi!"
        ),
        "ask_topup_amount": "How much (in UZS) would you like to top up?",
        "ask_topup_receipt": "Send a photo or screenshot of your payment receipt:",
        "topup_sent": "Top-up request ({amount:,.0f} UZS) and receipt sent to the administrator.",
        "profile_info": (
            "👤 <b>Your profile</b>\n"
            "ID: <code>{user_id}</code>\n"
            "Name: <b>{full_name}</b>\n"
            "Phone: <b>{phone}</b>\n"
            "Age: <b>{age}</b>\n"
            "Role: <b>{role}</b>\n"
            "Balance: <b>{balance:,.0f} UZS</b>"
        ),
        "my_orders_empty": "You have no trips yet.",
        "delete_confirm_ask": (
            "⚠️ Are you sure you want to delete your profile? "
            "Personal data will be removed, while completed trip records remain."
        ),
        "btn_confirm_delete": "🗑 Yes, delete profile",
        "profile_deleted": "Your profile has been deleted. Press /start to register again.",
        "delete_blocked_active_order": "Cannot delete profile while an active order exists.",
        "role_switch_blocked_order": "Finish or cancel your active trip before switching modes.",
    },
}


def get_lang(user_row: dict | None) -> str:
    if user_row and user_row.get("lang") in TEXTS:
        return user_row["lang"]
    return "ru"


def tr(lang: str, key: str, **kwargs) -> str:
    lang_map = TEXTS.get(lang, TEXTS["ru"])
    template = lang_map.get(key) or TEXTS["ru"].get(key) or key
    return template.format(**kwargs) if kwargs else template


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def get_all_menu_button_texts() -> set[str]:
    texts: set[str] = set()
    btn_keys = [
        "btn_order_taxi",
        "btn_order_later",
        "btn_active_trip",
        "btn_my_orders",
        "btn_profile",
        "btn_support",
        "btn_become_driver",
        "btn_switch_passenger",
        "btn_free_orders",
        "btn_topup",
        "btn_change_lang",
        "btn_delete_profile",
        "btn_skip_comment",
        "btn_skip_promo",
        "btn_cancel_action",
    ]
    for lang_dict in TEXTS.values():
        for k in btn_keys:
            if k in lang_dict:
                texts.add(lang_dict[k])
    return texts


ALL_MENU_TEXTS = get_all_menu_button_texts()

# ==============================================================================
# 3. СОСТОЯНИЯ FSM
# ==============================================================================

class RegStates(StatesGroup):
    waiting_for_full_name = State()
    waiting_for_phone = State()
    waiting_for_age = State()


class OrderStates(StatesGroup):
    waiting_for_pickup = State()
    waiting_for_destination = State()
    waiting_for_schedule_time = State()
    waiting_for_comment = State()
    waiting_for_promo = State()
    waiting_for_sos_reason = State()


class DriverStates(StatesGroup):
    waiting_for_verif_photo = State()
    waiting_for_trip_price = State()


class TopUpStates(StatesGroup):
    waiting_for_amount = State()
    waiting_for_receipt = State()


class SupportStates(StatesGroup):
    waiting_for_message = State()


class AdminStates(StatesGroup):
    waiting_for_password = State()
    waiting_for_promo_code = State()
    waiting_for_promo_discount = State()
    waiting_for_broadcast_text = State()
    waiting_for_balance_target = State()
    waiting_for_balance_delta = State()
    waiting_for_dm_target = State()
    waiting_for_dm_text = State()

# ==============================================================================
# 4. БАЗА ДАННЫХ (SQLITE + WAL + МИГРАЦИИ)
# ==============================================================================

def _connect_sync() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db_sync() -> None:
    db_parent = Path(DB_PATH).parent
    if str(db_parent) not in ("", "."):
        db_parent.mkdir(parents=True, exist_ok=True)

    with _connect_sync() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                phone TEXT,
                age INTEGER,
                lang TEXT NOT NULL DEFAULT 'ru',
                role TEXT NOT NULL DEFAULT 'passenger',
                balance REAL NOT NULL DEFAULT 0.0,
                verified INTEGER NOT NULL DEFAULT 0,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS orders (
                order_id INTEGER PRIMARY KEY AUTOINCREMENT,
                passenger_id INTEGER NOT NULL,
                driver_id INTEGER,
                pickup TEXT NOT NULL,
                destination TEXT NOT NULL,
                comment TEXT DEFAULT '',
                is_scheduled INTEGER NOT NULL DEFAULT 0,
                schedule_time TEXT DEFAULT '',
                promo_code TEXT DEFAULT '',
                discount_percent REAL NOT NULL DEFAULT 0.0,
                price REAL,
                commission REAL DEFAULT 0.0,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS promos (
                code TEXT PRIMARY KEY,
                discount REAL NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS promo_usages (
                code TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                order_id INTEGER,
                used_at TEXT NOT NULL,
                PRIMARY KEY (code, user_id)
            );

            CREATE INDEX IF NOT EXISTS idx_orders_status_sched_created
                ON orders (status, is_scheduled, created_at);
            CREATE INDEX IF NOT EXISTS idx_orders_passenger_status
                ON orders (passenger_id, status);
            CREATE INDEX IF NOT EXISTS idx_orders_driver_status
                ON orders (driver_id, status);
            """
        )
        _ensure_column(conn, "users", "is_deleted", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "orders", "promo_code", "TEXT DEFAULT ''")
        _ensure_column(conn, "orders", "discount_percent", "REAL NOT NULL DEFAULT 0.0")
        conn.commit()


async def db_execute(query: str, params: tuple = ()) -> int:
    def _run() -> int:
        with _connect_sync() as conn:
            cur = conn.execute(query, params)
            conn.commit()
            return cur.lastrowid or 0

    return await asyncio.to_thread(_run)


async def db_fetchone(query: str, params: tuple = ()) -> dict | None:
    def _run() -> dict | None:
        with _connect_sync() as conn:
            row = conn.execute(query, params).fetchone()
            return dict(row) if row else None

    return await asyncio.to_thread(_run)


async def db_fetchall(query: str, params: tuple = ()) -> list[dict]:
    def _run() -> list[dict]:
        with _connect_sync() as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    return await asyncio.to_thread(_run)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def get_user(user_id: int) -> dict | None:
    return await db_fetchone("SELECT * FROM users WHERE user_id = ?", (user_id,))


async def upsert_user_basic(user_id: int, username: str | None) -> dict:
    existing = await get_user(user_id)
    now = _now_iso()
    if existing is None:
        await db_execute(
            """
            INSERT INTO users (user_id, username, lang, role, balance, verified, is_deleted, created_at)
            VALUES (?, ?, 'ru', 'passenger', 0.0, 0, 0, ?)
            """,
            (user_id, username or "", now),
        )
    else:
        await db_execute(
            """
            UPDATE users
            SET username = COALESCE(?, username),
                is_deleted = 0
            WHERE user_id = ?
            """,
            (username, user_id),
        )
    user = await get_user(user_id)
    assert user is not None
    return user


async def get_user_active_order(user_id: int) -> dict | None:
    return await db_fetchone(
        """
        SELECT *
        FROM orders
        WHERE status IN ('pending', 'accepted', 'active')
          AND (passenger_id = ? OR driver_id = ?)
        ORDER BY order_id DESC
        LIMIT 1
        """,
        (user_id, user_id),
    )


async def validate_promo_for_user(code_raw: str, user_id: int) -> dict | None:
    code = code_raw.strip().upper()
    if not code:
        return None
    promo = await db_fetchone(
        "SELECT code, discount, is_active FROM promos WHERE UPPER(code) = ? AND is_active = 1",
        (code,),
    )
    if not promo:
        return None
    already_used = await db_fetchone(
        "SELECT 1 AS used FROM promo_usages WHERE UPPER(code) = ? AND user_id = ?",
        (promo["code"].upper(), user_id),
    )
    if already_used:
        return None
    return promo


async def record_promo_usage(code: str, user_id: int, order_id: int) -> None:
    await db_execute(
        """
        INSERT OR IGNORE INTO promo_usages (code, user_id, order_id, used_at)
        VALUES (?, ?, ?, ?)
        """,
        (code.upper(), user_id, order_id, _now_iso()),
    )


async def release_promo_usage_for_order(order_id: int) -> None:
    await db_execute("DELETE FROM promo_usages WHERE order_id = ?", (order_id,))

# ==============================================================================
# 5. БЕЗОПАСНАЯ ОТПРАВКА СООБЩЕНИЙ, УВЕДОМЛЕНИЯ ВЛАДЕЛЬЦУ И КЛАВИАТУРЫ
# ==============================================================================

async def safe_send_message(
    bot: Bot,
    chat_id: int,
    text: str,
    reply_markup=None,
    parse_mode: str | None = ParseMode.HTML,
) -> bool:
    chunks = [text[i : i + 3900] for i in range(0, len(text), 3900)] or [""]
    for idx, chunk in enumerate(chunks):
        markup = reply_markup if idx == len(chunks) - 1 else None
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=chunk,
                reply_markup=markup,
                parse_mode=parse_mode,
            )
        except TelegramForbiddenError:
            logger.info("Пользователь %s заблокировал бота или недоступен.", chat_id)
            return False
        except TelegramBadRequest as exc:
            if parse_mode:
                try:
                    await bot.send_message(
                        chat_id=chat_id,
                        text=chunk,
                        reply_markup=markup,
                        parse_mode=None,
                    )
                except Exception as inner_exc:
                    logger.warning("Не удалось отправить сообщение %s: %s", chat_id, inner_exc)
                    return False
            else:
                logger.warning("TelegramBadRequest для %s: %s", chat_id, exc)
                return False
        except Exception as exc:
            logger.warning("Ошибка отправки сообщения в чат %s: %s", chat_id, exc)
            return False
    return True


async def notify_owner_only(bot: Bot, text: str) -> None:
    """Отправляет служебные уведомления только на ADMIN_ID."""
    if ADMIN_ID > 0:
        await safe_send_message(bot, ADMIN_ID, text)


def build_lang_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🇷🇺 Русский", callback_data="set_lang_ru"),
                InlineKeyboardButton(text="🇺🇿 O'zbekcha", callback_data="set_lang_uz"),
                InlineKeyboardButton(text="🇬🇧 English", callback_data="set_lang_en"),
            ]
        ]
    )


def build_main_menu_keyboard(user: dict) -> ReplyKeyboardMarkup:
    lang = get_lang(user)
    role = user.get("role", "passenger")
    if role == "driver":
        rows = [
            [
                KeyboardButton(text=tr(lang, "btn_free_orders")),
                KeyboardButton(text=tr(lang, "btn_active_trip")),
            ],
            [
                KeyboardButton(text=tr(lang, "btn_topup")),
                KeyboardButton(text=tr(lang, "btn_my_orders")),
            ],
            [
                KeyboardButton(text=tr(lang, "btn_profile")),
                KeyboardButton(text=tr(lang, "btn_switch_passenger")),
            ],
            [
                KeyboardButton(text=tr(lang, "btn_support")),
                KeyboardButton(text=tr(lang, "btn_change_lang")),
            ],
            [KeyboardButton(text=tr(lang, "btn_delete_profile"))],
        ]
    else:
        rows = [
            [
                KeyboardButton(text=tr(lang, "btn_order_taxi")),
                KeyboardButton(text=tr(lang, "btn_order_later")),
            ],
            [
                KeyboardButton(text=tr(lang, "btn_active_trip")),
                KeyboardButton(text=tr(lang, "btn_my_orders")),
            ],
            [
                KeyboardButton(text=tr(lang, "btn_profile")),
                KeyboardButton(text=tr(lang, "btn_become_driver")),
            ],
            [
                KeyboardButton(text=tr(lang, "btn_support")),
                KeyboardButton(text=tr(lang, "btn_change_lang")),
            ],
            [KeyboardButton(text=tr(lang, "btn_delete_profile"))],
        ]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def build_skip_comment_keyboard(lang: str) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=tr(lang, "btn_skip_comment"))],
            [KeyboardButton(text=tr(lang, "btn_cancel_action"))],
        ],
        resize_keyboard=True,
    )


def build_skip_promo_keyboard(lang: str) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=tr(lang, "btn_skip_promo"))],
            [KeyboardButton(text=tr(lang, "btn_cancel_action"))],
        ],
        resize_keyboard=True,
    )


def build_cancel_only_keyboard(lang: str) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=tr(lang, "btn_cancel_action"))]],
        resize_keyboard=True,
    )


def build_passenger_trip_keyboard(order: dict, lang: str) -> InlineKeyboardMarkup:
    oid = order["order_id"]
    status = order["status"]
    buttons: list[list[InlineKeyboardButton]] = []
    if status == "pending":
        buttons.append(
            [InlineKeyboardButton(text=tr(lang, "btn_passenger_cancel"), callback_data=f"p_cancel_{oid}")]
        )
    elif status in ("accepted", "active"):
        buttons.append(
            [
                InlineKeyboardButton(text=tr(lang, "btn_passenger_cancel"), callback_data=f"p_cancel_{oid}"),
                InlineKeyboardButton(text=tr(lang, "btn_sos"), callback_data=f"sos_order_{oid}"),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def build_driver_trip_keyboard(order: dict, lang: str) -> InlineKeyboardMarkup:
    oid = order["order_id"]
    status = order["status"]
    buttons: list[list[InlineKeyboardButton]] = []
    if status == "accepted":
        buttons.append(
            [
                InlineKeyboardButton(text=tr(lang, "btn_start_trip"), callback_data=f"start_trip_{oid}"),
                InlineKeyboardButton(text=tr(lang, "btn_release_order"), callback_data=f"release_order_{oid}"),
            ]
        )
    elif status == "active":
        buttons.append(
            [
                InlineKeyboardButton(text=tr(lang, "btn_finish_trip"), callback_data=f"finish_trip_{oid}"),
                InlineKeyboardButton(text=tr(lang, "btn_sos"), callback_data=f"sos_order_{oid}"),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def show_main_menu(
    bot: Bot,
    chat_id: int,
    user: dict,
    prefix_text: str | None = None,
) -> None:
    lang = get_lang(user)
    if user.get("role") == "driver":
        ver_label = tr(lang, "verified_yes") if user.get("verified") else tr(lang, "verified_no")
        body = tr(
            lang,
            "welcome_driver",
            balance=float(user.get("balance") or 0.0),
            verified_label=ver_label,
        )
    else:
        body = tr(lang, "welcome_passenger")

    final_text = f"{prefix_text}\n\n{body}" if prefix_text else body
    await safe_send_message(
        bot=bot,
        chat_id=chat_id,
        text=final_text,
        reply_markup=build_main_menu_keyboard(user),
    )


async def send_active_trip_card(bot: Bot, chat_id: int, user: dict, order: dict) -> None:
    lang = get_lang(user)
    oid = order["order_id"]
    status = esc(order["status"])
    pickup = esc(order["pickup"])
    destination = esc(order["destination"])

    if order["passenger_id"] == user["user_id"]:
        driver_line = ""
        if order.get("driver_id"):
            drv = await get_user(int(order["driver_id"]))
            if drv:
                driver_line = (
                    f"Водитель / Haydovchi / Driver: <b>{esc(drv.get('full_name') or '—')}</b> "
                    f"({esc(drv.get('phone') or '—')})"
                )
        text = tr(
            lang,
            "active_trip_passenger",
            order_id=oid,
            status=status,
            pickup=pickup,
            destination=destination,
            driver_line=driver_line,
        )
        await safe_send_message(
            bot=bot,
            chat_id=chat_id,
            text=text,
            reply_markup=build_passenger_trip_keyboard(order, lang),
        )
    else:
        pax = await get_user(int(order["passenger_id"]))
        pax_name = esc((pax or {}).get("full_name") or "—")
        pax_phone = esc((pax or {}).get("phone") or "—")
        disc = float(order.get("discount_percent") or 0.0)
        promo_code = esc(order.get("promo_code") or "")
        promo_line = f"Promo: <b>{promo_code} (-{disc:.0f}%)</b>\n" if disc > 0 else ""
        text = tr(
            lang,
            "active_trip_driver",
            order_id=oid,
            status=status,
            passenger_name=pax_name,
            passenger_phone=pax_phone,
            pickup=pickup,
            destination=destination,
            promo_line=promo_line,
        )
        await safe_send_message(
            bot=bot,
            chat_id=chat_id,
            text=text,
            reply_markup=build_driver_trip_keyboard(order, lang),
        )


def is_admin_authenticated(user_id: int) -> bool:
    if not ADMIN_PASSWORD or user_id <= 0:
        return False
    exp = admin_sessions.get(user_id, 0.0)
    if time.monotonic() > exp:
        admin_sessions.pop(user_id, None)
        return False
    return True


def build_admin_panel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 Статистика", callback_data="adm_stats"),
                InlineKeyboardButton(text="👥 Все пользователи", callback_data="adm_users_0"),
            ],
            [
                InlineKeyboardButton(text="✉️ Написать юзеру", callback_data="adm_dm_user"),
                InlineKeyboardButton(text="📢 Рассылка всем", callback_data="adm_broadcast"),
            ],
            [
                InlineKeyboardButton(text="🎟 Добавить промокод", callback_data="adm_add_promo"),
                InlineKeyboardButton(text="📋 Список промокодов", callback_data="adm_list_promos"),
            ],
            [
                InlineKeyboardButton(text="💰 Изменить баланс юзера", callback_data="adm_edit_balance"),
                InlineKeyboardButton(text="💾 Бэкап БД", callback_data="adm_backup"),
            ],
        ]
    )

# ==============================================================================
# 6. ОСНОВНОЙ РОУТЕР И ОБРАБОТЧИКИ
# ==============================================================================

router = Router()


def _is_cancel_cmd(message: Message) -> bool:
    text = (message.text or "").strip().lower()
    return text in ("/cancel", "отмена", "bekor qilish", "cancel") or (message.text or "").strip() in ALL_MENU_TEXTS


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, bot: Bot) -> None:
    await state.clear()
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    await safe_send_message(
        bot=bot,
        chat_id=message.chat.id,
        text=tr(lang, "choose_lang"),
        reply_markup=build_lang_keyboard(),
    )
    if user.get("full_name") and user.get("phone"):
        await show_main_menu(bot, message.chat.id, user)
    else:
        await state.set_state(RegStates.waiting_for_full_name)
        await safe_send_message(
            bot=bot,
            chat_id=message.chat.id,
            text=tr(lang, "ask_reg_name"),
            reply_markup=ReplyKeyboardRemove(),
        )


@router.message(Command("help"))
async def cmd_help(message: Message, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    help_text = (
        "ℹ️ <b>Yo'ldosh Taxi</b>\n"
        "/start — меню и регистрация\n"
        "/cancel — отмена текущего шага\n"
        "/help — справка"
    )
    await safe_send_message(bot, message.chat.id, help_text, reply_markup=build_main_menu_keyboard(user))


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    current = await state.get_state()
    await state.clear()
    msg = tr(lang, "cancelled") if current else tr(lang, "nothing_to_cancel")
    await show_main_menu(bot, message.chat.id, user, prefix_text=msg)


@router.callback_query(F.data.startswith("set_lang_"))
async def cb_set_lang(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    new_lang = callback.data.removeprefix("set_lang_")
    if new_lang not in TEXTS:
        new_lang = "ru"
    user = await upsert_user_basic(callback.from_user.id, callback.from_user.username)
    await db_execute("UPDATE users SET lang = ? WHERE user_id = ?", (new_lang, user["user_id"]))
    user = await get_user(user["user_id"])
    assert user is not None

    if callback.message:
        await safe_send_message(
            bot=bot,
            chat_id=callback.message.chat.id,
            text=tr(new_lang, "lang_updated"),
        )
        if not user.get("full_name") or not user.get("phone"):
            await state.set_state(RegStates.waiting_for_full_name)
            await safe_send_message(
                bot=bot,
                chat_id=callback.message.chat.id,
                text=tr(new_lang, "ask_reg_name"),
                reply_markup=ReplyKeyboardRemove(),
            )
        else:
            await show_main_menu(bot, callback.message.chat.id, user)

# --- Регистрация ---

@router.message(RegStates.waiting_for_full_name)
async def reg_full_name(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    if not message.text:
        await safe_send_message(bot, message.chat.id, tr(lang, "send_text_please"))
        return
    name = " ".join(message.text.strip().split())
    if len(name) < 2 or len(name) > 80:
        await safe_send_message(bot, message.chat.id, tr(lang, "ask_reg_name"))
        return
    await state.update_data(full_name=name)
    await state.set_state(RegStates.waiting_for_phone)
    await safe_send_message(bot, message.chat.id, tr(lang, "ask_reg_phone"))


@router.message(RegStates.waiting_for_phone)
async def reg_phone(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    if not message.text:
        await safe_send_message(bot, message.chat.id, tr(lang, "send_text_please"))
        return
    phone = re.sub(r"[^\d+]", "", message.text.strip())
    if not re.fullmatch(r"\+?\d{9,15}", phone):
        await safe_send_message(bot, message.chat.id, tr(lang, "bad_phone"))
        return
    if not phone.startswith("+"):
        phone = "+" + phone
    await state.update_data(phone=phone)
    await state.set_state(RegStates.waiting_for_age)
    await safe_send_message(bot, message.chat.id, tr(lang, "ask_reg_age"))


@router.message(RegStates.waiting_for_age)
async def reg_age(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    if not message.text or not message.text.strip().isdigit():
        await safe_send_message(bot, message.chat.id, tr(lang, "bad_age"))
        return
    age = int(message.text.strip())
    if age < 14 or age > 100:
        await safe_send_message(bot, message.chat.id, tr(lang, "bad_age"))
        return

    data = await state.get_data()
    await db_execute(
        """
        UPDATE users
        SET full_name = ?, phone = ?, age = ?, is_deleted = 0
        WHERE user_id = ?
        """,
        (data.get("full_name", ""), data.get("phone", ""), age, user["user_id"]),
    )
    await state.clear()
    updated = await get_user(user["user_id"])
    assert updated is not None
    await show_main_menu(bot, message.chat.id, updated, prefix_text=tr(lang, "reg_done"))

# --- Создание заказа (обычный и «на потом») ---

async def _begin_order_flow(message: Message, state: FSMContext, bot: Bot, is_scheduled: int) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    active = await get_user_active_order(user["user_id"])
    if active:
        await safe_send_message(
            bot,
            message.chat.id,
            tr(lang, "active_order_exists", order_id=active["order_id"], status=esc(active["status"])),
            reply_markup=build_main_menu_keyboard(user),
        )
        return
    await state.clear()
    await state.set_state(OrderStates.waiting_for_pickup)
    await state.update_data(is_scheduled=is_scheduled, promo_code="", discount_percent=0.0, promo_fails=0)
    await safe_send_message(
        bot,
        message.chat.id,
        tr(lang, "ask_pickup"),
        reply_markup=build_cancel_only_keyboard(lang),
    )


@router.message(OrderStates.waiting_for_pickup)
async def order_pickup(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    if _is_cancel_cmd(message):
        await state.clear()
        await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "cancelled"))
        return
    if not message.text or len(message.text.strip()) < 2:
        await safe_send_message(bot, message.chat.id, tr(lang, "send_text_please"))
        return
    await state.update_data(pickup=" ".join(message.text.strip().split())[:200])
    await state.set_state(OrderStates.waiting_for_destination)
    await safe_send_message(bot, message.chat.id, tr(lang, "ask_destination"), reply_markup=build_cancel_only_keyboard(lang))


@router.message(OrderStates.waiting_for_destination)
async def order_destination(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    if _is_cancel_cmd(message):
        await state.clear()
        await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "cancelled"))
        return
    if not message.text or len(message.text.strip()) < 2:
        await safe_send_message(bot, message.chat.id, tr(lang, "send_text_please"))
        return
    await state.update_data(destination=" ".join(message.text.strip().split())[:200])
    data = await state.get_data()
    if int(data.get("is_scheduled") or 0) == 1:
        await state.set_state(OrderStates.waiting_for_schedule_time)
        await safe_send_message(bot, message.chat.id, tr(lang, "ask_schedule_time"), reply_markup=build_cancel_only_keyboard(lang))
    else:
        await state.update_data(schedule_time="")
        await state.set_state(OrderStates.waiting_for_comment)
        await safe_send_message(bot, message.chat.id, tr(lang, "ask_comment"), reply_markup=build_skip_comment_keyboard(lang))


@router.message(OrderStates.waiting_for_schedule_time)
async def order_schedule_time(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    if _is_cancel_cmd(message):
        await state.clear()
        await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "cancelled"))
        return
    if not message.text or len(message.text.strip()) < 2:
        await safe_send_message(bot, message.chat.id, tr(lang, "send_text_please"))
        return
    await state.update_data(schedule_time=" ".join(message.text.strip().split())[:100])
    await state.set_state(OrderStates.waiting_for_comment)
    await safe_send_message(bot, message.chat.id, tr(lang, "ask_comment"), reply_markup=build_skip_comment_keyboard(lang))


@router.message(OrderStates.waiting_for_comment)
async def order_comment(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    raw = (message.text or "").strip()
    if raw in (tr(lang, "btn_cancel_action"), "/cancel"):
        await state.clear()
        await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "cancelled"))
        return
    if raw in ALL_MENU_TEXTS and raw != tr(lang, "btn_skip_comment"):
        await state.clear()
        await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "cancelled"))
        return
    if not message.text:
        await safe_send_message(bot, message.chat.id, tr(lang, "send_text_please"))
        return

    comment = "" if raw == tr(lang, "btn_skip_comment") else " ".join(raw.split())[:250]
    await state.update_data(comment=comment)
    await state.set_state(OrderStates.waiting_for_promo)
    await safe_send_message(bot, message.chat.id, tr(lang, "ask_promo"), reply_markup=build_skip_promo_keyboard(lang))


async def _finalize_order_creation(message: Message, state: FSMContext, bot: Bot, user: dict, data: dict) -> None:
    lang = get_lang(user)
    active = await get_user_active_order(user["user_id"])
    if active:
        await state.clear()
        await safe_send_message(
            bot,
            message.chat.id,
            tr(lang, "active_order_exists", order_id=active["order_id"], status=esc(active["status"])),
            reply_markup=build_main_menu_keyboard(user),
        )
        return

    now = _now_iso()
    is_sched = int(data.get("is_scheduled") or 0)
    sched_time = str(data.get("schedule_time") or "")
    promo_code = str(data.get("promo_code") or "")
    discount_pct = float(data.get("discount_percent") or 0.0)
    comment = str(data.get("comment") or "")
    pickup = str(data.get("pickup") or "")
    destination = str(data.get("destination") or "")

    order_id = await db_execute(
        """
        INSERT INTO orders (
            passenger_id, pickup, destination, comment,
            is_scheduled, schedule_time, promo_code, discount_percent,
            status, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
        """,
        (
            user["user_id"],
            pickup,
            destination,
            comment,
            is_sched,
            sched_time,
            promo_code,
            discount_pct,
            now,
            now,
        ),
    )

    if promo_code and discount_pct > 0 and order_id > 0:
        await record_promo_usage(promo_code, user["user_id"], order_id)

    await state.clear()

    schedule_line = f"Время / Vaqt / Time: <b>{esc(sched_time)}</b>\n" if sched_time else ""
    promo_line = f"Promo: <b>{esc(promo_code)} (-{discount_pct:.0f}%)</b>\n" if discount_pct > 0 else ""
    comment_line = f"Комментарий / Izoh / Note: <b>{esc(comment)}</b>\n" if comment else ""

    summary = tr(
        lang,
        "order_created",
        order_id=order_id,
        pickup=esc(pickup),
        destination=esc(destination),
        schedule_line=schedule_line,
        promo_line=promo_line,
        comment_line=comment_line,
    )
    await show_main_menu(bot, message.chat.id, user, prefix_text=summary)

    drivers = await db_fetchall(
        """
        SELECT user_id, lang
        FROM users
        WHERE role = 'driver'
          AND verified = 1
          AND is_deleted = 0
          AND balance >= ?
          AND user_id != ?
        """,
        (MIN_BALANCE_TO_ACCEPT, user["user_id"]),
    )
    for drv in drivers:
        d_lang = get_lang(drv)
        card = tr(
            d_lang,
            "free_order_card",
            order_id=order_id,
            pickup=esc(pickup),
            destination=esc(destination),
            schedule_line=schedule_line,
            promo_line=promo_line,
            comment_line=comment_line,
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=tr(d_lang, "btn_accept_order", order_id=order_id),
                        callback_data=f"accept_order_{order_id}",
                    )
                ]
            ]
        )
        await safe_send_message(bot, int(drv["user_id"]), card, reply_markup=kb)


@router.message(OrderStates.waiting_for_promo)
async def order_promo(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    raw = (message.text or "").strip()

    if raw in (tr(lang, "btn_cancel_action"), "/cancel"):
        await state.clear()
        await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "cancelled"))
        return
    if raw in ALL_MENU_TEXTS and raw != tr(lang, "btn_skip_promo"):
        await state.clear()
        await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "cancelled"))
        return
    if not message.text:
        await safe_send_message(bot, message.chat.id, tr(lang, "send_text_please"))
        return

    data = await state.get_data()
    if raw == tr(lang, "btn_skip_promo"):
        await _finalize_order_creation(message, state, bot, user, data)
        return

    promo = await validate_promo_for_user(raw, user["user_id"])
    if promo:
        disc = float(promo["discount"])
        pcode = str(promo["code"]).upper()
        await state.update_data(promo_code=pcode, discount_percent=disc)
        await safe_send_message(bot, message.chat.id, tr(lang, "promo_applied", code=esc(pcode), discount=f"{disc:.0f}"))
        new_data = await state.get_data()
        await _finalize_order_creation(message, state, bot, user, new_data)
        return

    fails = int(data.get("promo_fails") or 0) + 1
    if fails >= 3:
        await safe_send_message(bot, message.chat.id, tr(lang, "promo_attempts_exhausted"))
        await _finalize_order_creation(message, state, bot, user, data)
    else:
        await state.update_data(promo_fails=fails)
        await safe_send_message(
            bot,
            message.chat.id,
            tr(lang, "promo_invalid", left=3 - fails),
            reply_markup=build_skip_promo_keyboard(lang),
        )

# --- Управление поездкой, отмена, SOS, водитель ---

@router.callback_query(F.data.startswith("accept_order_"))
async def cb_accept_order(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    order_id = int(callback.data.removeprefix("accept_order_"))
    driver = await upsert_user_basic(callback.from_user.id, callback.from_user.username)
    lang = get_lang(driver)

    if not driver.get("verified"):
        await safe_send_message(bot, callback.from_user.id, tr(lang, "driver_not_verified"))
        return

    bal = float(driver.get("balance") or 0.0)
    if bal < MIN_BALANCE_TO_ACCEPT:
        await safe_send_message(
            bot,
            callback.from_user.id,
            tr(lang, "driver_low_balance", balance=bal, min_bal=MIN_BALANCE_TO_ACCEPT),
        )
        return

    active = await get_user_active_order(driver["user_id"])
    if active:
        await safe_send_message(
            bot,
            callback.from_user.id,
            tr(lang, "active_order_exists", order_id=active["order_id"], status=esc(active["status"])),
        )
        return

    order = await db_fetchone("SELECT * FROM orders WHERE order_id = ?", (order_id,))
    if not order:
        await safe_send_message(bot, callback.from_user.id, tr(lang, "order_taken_by_other"))
        return

    if int(order["passenger_id"]) == driver["user_id"]:
        await safe_send_message(bot, callback.from_user.id, tr(lang, "cannot_take_own_order"))
        return

    now = _now_iso()

    def _claim() -> bool:
        with _connect_sync() as conn:
            cur = conn.execute(
                """
                UPDATE orders
                SET driver_id = ?, status = 'accepted', updated_at = ?
                WHERE order_id = ? AND status = 'pending' AND passenger_id != ?
                """,
                (driver["user_id"], now, order_id, driver["user_id"]),
            )
            conn.commit()
            return cur.rowcount > 0

    claimed = await asyncio.to_thread(_claim)
    if not claimed:
        await safe_send_message(bot, callback.from_user.id, tr(lang, "order_taken_by_other"))
        return

    updated_order = await db_fetchone("SELECT * FROM orders WHERE order_id = ?", (order_id,))
    assert updated_order is not None
    pax = await get_user(int(updated_order["passenger_id"]))

    await safe_send_message(
        bot,
        callback.from_user.id,
        tr(
            lang,
            "order_accepted_driver",
            order_id=order_id,
            passenger_name=esc((pax or {}).get("full_name") or "—"),
            passenger_phone=esc((pax or {}).get("phone") or "—"),
            pickup=esc(updated_order["pickup"]),
            destination=esc(updated_order["destination"]),
        ),
        reply_markup=build_driver_trip_keyboard(updated_order, lang),
    )

    if pax:
        p_lang = get_lang(pax)
        await safe_send_message(
            bot,
            int(pax["user_id"]),
            tr(
                p_lang,
                "order_accepted_passenger",
                order_id=order_id,
                driver_name=esc(driver.get("full_name") or "—"),
                driver_phone=esc(driver.get("phone") or "—"),
            ),
            reply_markup=build_passenger_trip_keyboard(updated_order, p_lang),
        )


@router.callback_query(F.data.startswith("release_order_"))
async def cb_release_order(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    order_id = int(callback.data.removeprefix("release_order_"))
    driver = await upsert_user_basic(callback.from_user.id, callback.from_user.username)
    lang = get_lang(driver)
    now = _now_iso()

    def _release() -> bool:
        with _connect_sync() as conn:
            cur = conn.execute(
                """
                UPDATE orders
                SET driver_id = NULL, status = 'pending', updated_at = ?
                WHERE order_id = ? AND driver_id = ? AND status = 'accepted'
                """,
                (now, order_id, driver["user_id"]),
            )
            conn.commit()
            return cur.rowcount > 0

    released = await asyncio.to_thread(_release)
    if not released:
        await safe_send_message(bot, callback.from_user.id, tr(lang, "no_active_trip"))
        return

    order = await db_fetchone("SELECT * FROM orders WHERE order_id = ?", (order_id,))
    await show_main_menu(bot, callback.from_user.id, driver, prefix_text=tr(lang, "order_released_driver", order_id=order_id))

    if order:
        pax = await get_user(int(order["passenger_id"]))
        if pax:
            p_lang = get_lang(pax)
            await safe_send_message(
                bot,
                int(pax["user_id"]),
                tr(p_lang, "order_released_passenger", order_id=order_id),
                reply_markup=build_passenger_trip_keyboard(order, p_lang),
            )


@router.callback_query(F.data.startswith("start_trip_"))
async def cb_start_trip(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    order_id = int(callback.data.removeprefix("start_trip_"))
    driver = await upsert_user_basic(callback.from_user.id, callback.from_user.username)
    lang = get_lang(driver)
    now = _now_iso()

    def _start() -> bool:
        with _connect_sync() as conn:
            cur = conn.execute(
                """
                UPDATE orders
                SET status = 'active', updated_at = ?
                WHERE order_id = ? AND driver_id = ? AND status = 'accepted'
                """,
                (now, order_id, driver["user_id"]),
            )
            conn.commit()
            return cur.rowcount > 0

    started = await asyncio.to_thread(_start)
    if not started:
        await safe_send_message(bot, callback.from_user.id, tr(lang, "no_active_trip"))
        return

    order = await db_fetchone("SELECT * FROM orders WHERE order_id = ?", (order_id,))
    assert order is not None
    await safe_send_message(
        bot,
        callback.from_user.id,
        tr(lang, "trip_started", order_id=order_id),
        reply_markup=build_driver_trip_keyboard(order, lang),
    )
    pax = await get_user(int(order["passenger_id"]))
    if pax:
        p_lang = get_lang(pax)
        await safe_send_message(
            bot,
            int(pax["user_id"]),
            tr(p_lang, "trip_started", order_id=order_id),
            reply_markup=build_passenger_trip_keyboard(order, p_lang),
        )


@router.callback_query(F.data.startswith("finish_trip_"))
async def cb_finish_trip(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    order_id = int(callback.data.removeprefix("finish_trip_"))
    driver = await upsert_user_basic(callback.from_user.id, callback.from_user.username)
    lang = get_lang(driver)

    order = await db_fetchone(
        "SELECT * FROM orders WHERE order_id = ? AND driver_id = ? AND status = 'active'",
        (order_id, driver["user_id"]),
    )
    if not order:
        await safe_send_message(bot, callback.from_user.id, tr(lang, "no_active_trip"))
        return

    disc = float(order.get("discount_percent") or 0.0)
    pcode = esc(order.get("promo_code") or "")
    promo_hint = (
        f"Применён промокод <b>{pcode}</b> (скидка <b>{disc:.0f}%</b> — укажите итоговую сумму с учётом скидки)."
        if disc > 0
        else ""
    )

    await state.set_state(DriverStates.waiting_for_trip_price)
    await state.update_data(finishing_order_id=order_id)
    await safe_send_message(
        bot,
        callback.from_user.id,
        tr(lang, "ask_final_price", promo_hint=promo_hint),
        reply_markup=build_cancel_only_keyboard(lang),
    )


@router.message(DriverStates.waiting_for_trip_price)
async def driver_finish_price(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    driver = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(driver)
    if _is_cancel_cmd(message):
        await state.clear()
        await show_main_menu(bot, message.chat.id, driver, prefix_text=tr(lang, "cancelled"))
        return

    raw_text = (message.text or "").replace(" ", "").replace(",", ".").strip()
    try:
        price = float(raw_text)
    except ValueError:
        await safe_send_message(bot, message.chat.id, tr(lang, "send_number_please"))
        return

    if price <= 0 or price > 100_000_000:
        await safe_send_message(bot, message.chat.id, tr(lang, "send_number_please"))
        return

    data = await state.get_data()
    order_id = int(data.get("finishing_order_id") or 0)
    commission = round(price * (COMMISSION_PERCENT / 100.0), 2)
    now = _now_iso()

    def _complete() -> tuple[bool, float, dict | None]:
        with _connect_sync() as conn:
            cur = conn.execute(
                """
                UPDATE orders
                SET status = 'completed', price = ?, commission = ?, updated_at = ?
                WHERE order_id = ? AND driver_id = ? AND status = 'active'
                """,
                (price, commission, now, order_id, driver["user_id"]),
            )
            if cur.rowcount == 0:
                conn.rollback()
                return False, 0.0, None
            conn.execute(
                "UPDATE users SET balance = balance - ? WHERE user_id = ?",
                (commission, driver["user_id"]),
            )
            u_row = conn.execute("SELECT * FROM users WHERE user_id = ?", (driver["user_id"],)).fetchone()
            o_row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            conn.commit()
            new_bal = float(u_row["balance"]) if u_row else 0.0
            return True, new_bal, (dict(o_row) if o_row else None)

    ok, new_balance, finished_order = await asyncio.to_thread(_complete)
    await state.clear()

    if not ok or not finished_order:
        await safe_send_message(bot, message.chat.id, tr(lang, "no_active_trip"))
        return

    low_bal_warning = ""
    if new_balance < MIN_BALANCE_TO_ACCEPT or new_balance < 0:
        low_bal_warning = (
            f"⚠️ Баланс ниже минимального ({MIN_BALANCE_TO_ACCEPT:,.0f} сум). "
            "Пополните баланс для взятия следующих заказов."
        )

    driver_refreshed = await get_user(driver["user_id"])
    assert driver_refreshed is not None
    await show_main_menu(
        bot,
        message.chat.id,
        driver_refreshed,
        prefix_text=tr(
            lang,
            "trip_completed_driver",
            order_id=order_id,
            price=price,
            comm_pct=COMMISSION_PERCENT,
            commission=commission,
            balance=new_balance,
            low_bal_warning=low_bal_warning,
        ),
    )

    pax = await get_user(int(finished_order["passenger_id"]))
    if pax:
        p_lang = get_lang(pax)
        await safe_send_message(
            bot,
            int(pax["user_id"]),
            tr(p_lang, "trip_completed_passenger", order_id=order_id, price=price),
        )


@router.callback_query(F.data.startswith("p_cancel_"))
async def cb_passenger_cancel(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    order_id = int(callback.data.removeprefix("p_cancel_"))
    user = await upsert_user_basic(callback.from_user.id, callback.from_user.username)
    lang = get_lang(user)
    order = await db_fetchone("SELECT * FROM orders WHERE order_id = ? AND passenger_id = ?", (order_id, user["user_id"]))
    if not order or order["status"] not in ("pending", "accepted", "active"):
        await safe_send_message(bot, callback.from_user.id, tr(lang, "no_active_trip"))
        return

    if order["status"] == "accepted":
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text=tr(lang, "btn_confirm_cancel"), callback_data=f"p_cancel_yes_{order_id}"),
                    InlineKeyboardButton(text=tr(lang, "btn_keep_order"), callback_data=f"p_cancel_no_{order_id}"),
                ]
            ]
        )
        await safe_send_message(
            bot,
            callback.from_user.id,
            tr(lang, "order_cancel_confirm", order_id=order_id),
            reply_markup=kb,
        )
        return

    now = _now_iso()
    await db_execute(
        "UPDATE orders SET status = 'cancelled', updated_at = ? WHERE order_id = ? AND passenger_id = ?",
        (now, order_id, user["user_id"]),
    )
    await release_promo_usage_for_order(order_id)
    await show_main_menu(
        bot,
        callback.from_user.id,
        user,
        prefix_text=tr(lang, "order_cancelled_by_passenger", order_id=order_id),
    )


@router.callback_query(F.data.startswith("p_cancel_yes_"))
async def cb_passenger_cancel_yes(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    order_id = int(callback.data.removeprefix("p_cancel_yes_"))
    user = await upsert_user_basic(callback.from_user.id, callback.from_user.username)
    lang = get_lang(user)
    now = _now_iso()
    order = await db_fetchone("SELECT * FROM orders WHERE order_id = ? AND passenger_id = ?", (order_id, user["user_id"]))
    await db_execute(
        """
        UPDATE orders
        SET status = 'cancelled', updated_at = ?
        WHERE order_id = ? AND passenger_id = ? AND status IN ('pending', 'accepted', 'active')
        """,
        (now, order_id, user["user_id"]),
    )
    await release_promo_usage_for_order(order_id)
    await show_main_menu(
        bot,
        callback.from_user.id,
        user,
        prefix_text=tr(lang, "order_cancelled_by_passenger", order_id=order_id),
    )
    if order and order.get("driver_id"):
        await safe_send_message(
            bot,
            int(order["driver_id"]),
            f"⚠️ Пассажир отменил заказ #{order_id}.",
        )


@router.callback_query(F.data.startswith("p_cancel_no_"))
async def cb_passenger_cancel_no(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    order_id = int(callback.data.removeprefix("p_cancel_no_"))
    user = await upsert_user_basic(callback.from_user.id, callback.from_user.username)
    order = await db_fetchone("SELECT * FROM orders WHERE order_id = ?", (order_id,))
    if order:
        await send_active_trip_card(bot, callback.from_user.id, user, order)


@router.callback_query(F.data.startswith("sos_order_"))
async def cb_sos_order(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    order_id = int(callback.data.removeprefix("sos_order_"))
    user = await upsert_user_basic(callback.from_user.id, callback.from_user.username)
    lang = get_lang(user)
    await state.set_state(OrderStates.waiting_for_sos_reason)
    await state.update_data(sos_order_id=order_id)
    await safe_send_message(
        bot,
        callback.from_user.id,
        tr(lang, "ask_sos"),
        reply_markup=build_cancel_only_keyboard(lang),
    )


@router.message(OrderStates.waiting_for_sos_reason)
async def handle_sos_reason(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    if _is_cancel_cmd(message):
        await state.clear()
        await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "cancelled"))
        return
    reason = esc((message.text or "").strip()[:500] or "Без описания")
    data = await state.get_data()
    oid = int(data.get("sos_order_id") or 0)
    await state.clear()

    sos_alert = (
        f"🚨 <b>SOS СИГНАЛ</b>\n"
        f"От: <b>{esc(user.get('full_name') or '—')}</b> "
        f"(ID: <code>{user['user_id']}</code>, тел: {esc(user.get('phone') or '—')})\n"
        f"Заказ: <b>#{oid}</b>\n"
        f"Причина: <b>{reason}</b>"
    )
    await notify_owner_only(bot, sos_alert)
    await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "sos_sent"))

# --- Верификация, пополнение баланса, поддержка, удаление профиля ---

@router.message(DriverStates.waiting_for_verif_photo)
async def handle_verif_photo(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    if _is_cancel_cmd(message):
        await state.clear()
        await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "cancelled"))
        return
    if not message.photo:
        await safe_send_message(bot, message.chat.id, tr(lang, "ask_verif_photo"))
        return

    photo_id = message.photo[-1].file_id
    await state.clear()
    if ADMIN_ID > 0:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="✅ Верифицировать", callback_data=f"adm_verif_ok_{user['user_id']}"),
                    InlineKeyboardButton(text="❌ Отклонить", callback_data=f"adm_verif_no_{user['user_id']}"),
                ]
            ]
        )
        caption = (
            f"🪪 <b>Заявка на верификацию водителя</b>\n"
            f"Имя: <b>{esc(user.get('full_name') or '—')}</b>\n"
            f"Телефон: <b>{esc(user.get('phone') or '—')}</b>\n"
            f"ID: <code>{user['user_id']}</code>"
        )
        try:
            await bot.send_photo(chat_id=ADMIN_ID, photo=photo_id, caption=caption, reply_markup=kb)
        except Exception as exc:
            logger.warning("Не удалось отправить фото верификации на ADMIN_ID: %s", exc)

    await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "verif_sent"))


@router.message(TopUpStates.waiting_for_amount)
async def handle_topup_amount(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    if _is_cancel_cmd(message):
        await state.clear()
        await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "cancelled"))
        return
    raw = (message.text or "").replace(" ", "").replace(",", ".").strip()
    try:
        amount = float(raw)
    except ValueError:
        await safe_send_message(bot, message.chat.id, tr(lang, "send_number_please"))
        return
    if amount <= 0 or amount > 100_000_000:
        await safe_send_message(bot, message.chat.id, tr(lang, "send_number_please"))
        return
    await state.update_data(topup_amount=amount)
    await state.set_state(TopUpStates.waiting_for_receipt)
    await safe_send_message(bot, message.chat.id, tr(lang, "ask_topup_receipt"), reply_markup=build_cancel_only_keyboard(lang))


@router.message(TopUpStates.waiting_for_receipt)
async def handle_topup_receipt(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    if _is_cancel_cmd(message):
        await state.clear()
        await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "cancelled"))
        return
    if not message.photo and not message.document:
        await safe_send_message(bot, message.chat.id, tr(lang, "ask_topup_receipt"))
        return

    data = await state.get_data()
    amount = float(data.get("topup_amount") or 0.0)
    amount_int = int(round(amount))
    await state.clear()

    if ADMIN_ID > 0:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=f"✅ Начислить {amount_int:,} сум",
                        callback_data=f"adm_topup_ok_{user['user_id']}_{amount_int}",
                    ),
                    InlineKeyboardButton(
                        text="❌ Отклонить чек",
                        callback_data=f"adm_topup_no_{user['user_id']}",
                    ),
                ]
            ]
        )
        caption = (
            f"💳 <b>Заявка на пополнение баланса</b>\n"
            f"Пользователь: <b>{esc(user.get('full_name') or '—')}</b> (ID: <code>{user['user_id']}</code>)\n"
            f"Сумма: <b>{amount:,.0f} сум</b>"
        )
        try:
            if message.photo:
                await bot.send_photo(chat_id=ADMIN_ID, photo=message.photo[-1].file_id, caption=caption, reply_markup=kb)
            elif message.document:
                await bot.send_document(chat_id=ADMIN_ID, document=message.document.file_id, caption=caption, reply_markup=kb)
        except Exception as exc:
            logger.warning("Не удалось отправить чек на ADMIN_ID: %s", exc)

    await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "topup_sent", amount=amount))


@router.message(SupportStates.waiting_for_message)
async def handle_support_message(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    if _is_cancel_cmd(message):
        await state.clear()
        await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "cancelled"))
        return
    if not message.text or len(message.text.strip()) < 2:
        await safe_send_message(bot, message.chat.id, tr(lang, "send_text_please"))
        return
    txt = esc(message.text.strip()[:1000])
    await state.clear()

    await notify_owner_only(
        bot,
        f"💬 <b>Сообщение в поддержку</b>\n"
        f"От: <b>{esc(user.get('full_name') or '—')}</b> (ID: <code>{user['user_id']}</code>)\n"
        f"Текст: {txt}",
    )
    await show_main_menu(bot, message.chat.id, user, prefix_text=tr(lang, "support_sent"))


@router.callback_query(F.data == "confirm_delete_profile")
async def cb_confirm_delete_profile(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    await state.clear()
    user = await upsert_user_basic(callback.from_user.id, callback.from_user.username)
    lang = get_lang(user)
    active = await get_user_active_order(user["user_id"])
    if active:
        await safe_send_message(bot, callback.from_user.id, tr(lang, "delete_blocked_active_order"))
        return

    await db_execute(
        """
        UPDATE users
        SET full_name = 'Deleted User', phone = '', age = NULL, verified = 0, is_deleted = 1
        WHERE user_id = ?
        """,
        (user["user_id"],),
    )
    await safe_send_message(bot, callback.from_user.id, tr(lang, "profile_deleted"), reply_markup=ReplyKeyboardRemove())

# --- Кнопки главного меню ---

@router.message(StateFilter(None))
async def handle_main_menu_buttons(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    user = await upsert_user_basic(message.from_user.id, message.from_user.username)
    lang = get_lang(user)
    txt = (message.text or "").strip()

    if not user.get("full_name") or not user.get("phone"):
        await state.set_state(RegStates.waiting_for_full_name)
        await safe_send_message(bot, message.chat.id, tr(lang, "ask_reg_name"), reply_markup=ReplyKeyboardRemove())
        return

    if txt == tr(lang, "btn_order_taxi"):
        await _begin_order_flow(message, state, bot, is_scheduled=0)
    elif txt == tr(lang, "btn_order_later"):
        await _begin_order_flow(message, state, bot, is_scheduled=1)
    elif txt == tr(lang, "btn_active_trip"):
        active = await get_user_active_order(user["user_id"])
        if not active:
            await safe_send_message(bot, message.chat.id, tr(lang, "no_active_trip"))
        else:
            await send_active_trip_card(bot, message.chat.id, user, active)
    elif txt == tr(lang, "btn_my_orders"):
        rows = await db_fetchall(
            """
            SELECT * FROM orders
            WHERE passenger_id = ? OR driver_id = ?
            ORDER BY order_id DESC
            LIMIT 10
            """,
            (user["user_id"], user["user_id"]),
        )
        if not rows:
            await safe_send_message(bot, message.chat.id, tr(lang, "my_orders_empty"))
        else:
            lines = ["📜 <b>Последние поездки:</b>"]
            for r in rows:
                price_str = f" | <b>{float(r['price']):,.0f}</b>" if r.get("price") else ""
                lines.append(
                    f"• #{r['order_id']} [{esc(r['status'])}]{price_str}: "
                    f"{esc(r['pickup'])} → {esc(r['destination'])}"
                )
            await safe_send_message(bot, message.chat.id, "\n".join(lines))
    elif txt == tr(lang, "btn_profile"):
        info = tr(
            lang,
            "profile_info",
            user_id=user["user_id"],
            full_name=esc(user.get("full_name") or "—"),
            phone=esc(user.get("phone") or "—"),
            age=esc(user.get("age") or "—"),
            role=esc(user.get("role") or "passenger"),
            balance=float(user.get("balance") or 0.0),
        )
        await safe_send_message(bot, message.chat.id, info)
    elif txt == tr(lang, "btn_become_driver"):
        if await get_user_active_order(user["user_id"]):
            await safe_send_message(bot, message.chat.id, tr(lang, "role_switch_blocked_order"))
            return
        await db_execute("UPDATE users SET role = 'driver' WHERE user_id = ?", (user["user_id"],))
        refreshed = await get_user(user["user_id"])
        assert refreshed is not None
        await show_main_menu(bot, message.chat.id, refreshed)
        if not refreshed.get("verified"):
            await state.set_state(DriverStates.waiting_for_verif_photo)
            await safe_send_message(
                bot,
                message.chat.id,
                tr(lang, "driver_not_verified") + "\n\n" + tr(lang, "ask_verif_photo"),
                reply_markup=build_cancel_only_keyboard(lang),
            )
    elif txt == tr(lang, "btn_switch_passenger"):
        if await get_user_active_order(user["user_id"]):
            await safe_send_message(bot, message.chat.id, tr(lang, "role_switch_blocked_order"))
            return
        await db_execute("UPDATE users SET role = 'passenger' WHERE user_id = ?", (user["user_id"],))
        refreshed = await get_user(user["user_id"])
        assert refreshed is not None
        await show_main_menu(bot, message.chat.id, refreshed)
    elif txt == tr(lang, "btn_free_orders"):
        if not user.get("verified"):
            await state.set_state(DriverStates.waiting_for_verif_photo)
            await safe_send_message(
                bot,
                message.chat.id,
                tr(lang, "driver_not_verified") + "\n\n" + tr(lang, "ask_verif_photo"),
                reply_markup=build_cancel_only_keyboard(lang),
            )
            return
        bal = float(user.get("balance") or 0.0)
        if bal < MIN_BALANCE_TO_ACCEPT:
            await safe_send_message(
                bot,
                message.chat.id,
                tr(lang, "driver_low_balance", balance=bal, min_bal=MIN_BALANCE_TO_ACCEPT),
            )
            return
        orders = await db_fetchall(
            """
            SELECT * FROM orders
            WHERE status = 'pending' AND passenger_id != ?
            ORDER BY order_id DESC
            LIMIT 10
            """,
            (user["user_id"],),
        )
        if not orders:
            await safe_send_message(bot, message.chat.id, tr(lang, "no_free_orders"))
        else:
            for o in orders:
                sched_line = f"Время: <b>{esc(o['schedule_time'])}</b>\n" if o.get("schedule_time") else ""
                promo_line = (
                    f"Promo: <b>{esc(o['promo_code'])} (-{float(o['discount_percent']):.0f}%)</b>\n"
                    if float(o.get("discount_percent") or 0.0) > 0
                    else ""
                )
                comment_line = f"Комментарий: <b>{esc(o['comment'])}</b>\n" if o.get("comment") else ""
                card = tr(
                    lang,
                    "free_order_card",
                    order_id=o["order_id"],
                    pickup=esc(o["pickup"]),
                    destination=esc(o["destination"]),
                    schedule_line=sched_line,
                    promo_line=promo_line,
                    comment_line=comment_line,
                )
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text=tr(lang, "btn_accept_order", order_id=o["order_id"]),
                                callback_data=f"accept_order_{o['order_id']}",
                            )
                        ]
                    ]
                )
                await safe_send_message(bot, message.chat.id, card, reply_markup=kb)
    elif txt == tr(lang, "btn_topup"):
        await state.set_state(TopUpStates.waiting_for_amount)
        await safe_send_message(bot, message.chat.id, tr(lang, "ask_topup_amount"), reply_markup=build_cancel_only_keyboard(lang))
    elif txt == tr(lang, "btn_support"):
        await state.set_state(SupportStates.waiting_for_message)
        await safe_send_message(bot, message.chat.id, tr(lang, "ask_support"), reply_markup=build_cancel_only_keyboard(lang))
    elif txt == tr(lang, "btn_change_lang"):
        await safe_send_message(bot, message.chat.id, tr(lang, "choose_lang"), reply_markup=build_lang_keyboard())
    elif txt == tr(lang, "btn_delete_profile"):
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=tr(lang, "btn_confirm_delete"), callback_data="confirm_delete_profile")]
            ]
        )
        await safe_send_message(bot, message.chat.id, tr(lang, "delete_confirm_ask"), reply_markup=kb)
    else:
        await show_main_menu(bot, message.chat.id, user)

# ==============================================================================
# 7. АДМИН-ПАНЕЛЬ (ВХОД ПО ПАРОЛЮ ДЛЯ ВСЕХ, УВЕДОМЛЕНИЯ ТОЛЬКО НА ADMIN_ID)
# ==============================================================================

async def send_db_backup_to_admin(bot: Bot, reason: str = "авто-бэкап") -> bool:
    if ADMIN_ID <= 0 or not os.path.exists(DB_PATH):
        return False

    tmp_fd, tmp_name = tempfile.mkstemp(suffix=".db", prefix="yoldosh_backup_")
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)

    def _create_snapshot() -> bool:
        with _connect_sync() as src, sqlite3.connect(str(tmp_path)) as dst:
            src.backup(dst)
            check_row = dst.execute("PRAGMA integrity_check;").fetchone()
            return bool(check_row and str(check_row[0]).lower() == "ok")

    try:
        healthy = await asyncio.to_thread(_create_snapshot)
        if not healthy:
            logger.error("Проверка целостности бэкапа БД не пройдена.")
            return False
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M")
        doc = FSInputFile(path=str(tmp_path), filename=f"yoldosh_taxi_{stamp}.db")
        await bot.send_document(
            chat_id=ADMIN_ID,
            document=doc,
            caption=f"💾 Бэкап базы данных ({esc(reason)}) — <code>{stamp} UTC</code>",
        )
        return True
    except Exception as exc:
        logger.warning("Ошибка отправки бэкапа на ADMIN_ID: %s", exc)
        return False
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    uid = message.from_user.id
    if not ADMIN_PASSWORD:
        await safe_send_message(bot, message.chat.id, "⚠️ Пароль администратора (ADMIN_PASSWORD) не задан.")
        return

    if is_admin_authenticated(uid):
        await safe_send_message(
            bot,
            message.chat.id,
            "🛠 <b>Админ-панель Yo'ldosh Taxi</b>",
            reply_markup=build_admin_panel_keyboard(),
        )
        return

    now_m = time.monotonic()
    fails = [t for t in admin_failed_attempts.get(uid, []) if now_m - t < ADMIN_LOCKOUT_SEC]
    admin_failed_attempts[uid] = fails
    if len(fails) >= ADMIN_MAX_FAILED_ATTEMPTS:
        rem = int(ADMIN_LOCKOUT_SEC - (now_m - fails[0]))
        await safe_send_message(bot, message.chat.id, f"⛔ Доступ заблокирован. Повторите через {rem} сек.")
        return

    await state.set_state(AdminStates.waiting_for_password)
    await safe_send_message(
        bot,
        message.chat.id,
        "🔐 Введите пароль администратора:",
        reply_markup=build_cancel_only_keyboard("ru"),
    )


@router.message(AdminStates.waiting_for_password)
async def admin_check_password(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    uid = message.from_user.id
    if not ADMIN_PASSWORD:
        await state.clear()
        return

    if _is_cancel_cmd(message):
        await state.clear()
        user = await upsert_user_basic(uid, message.from_user.username)
        await show_main_menu(bot, message.chat.id, user, prefix_text="Вход в админ-панель отменён.")
        return

    now_m = time.monotonic()
    fails = [t for t in admin_failed_attempts.get(uid, []) if now_m - t < ADMIN_LOCKOUT_SEC]
    if len(fails) >= ADMIN_MAX_FAILED_ATTEMPTS:
        await state.clear()
        await safe_send_message(bot, message.chat.id, "⛔ Превышено число попыток входа.")
        return

    entered = (message.text or "").encode("utf-8")
    expected = ADMIN_PASSWORD.encode("utf-8")

    if hmac.compare_digest(entered, expected):
        admin_failed_attempts.pop(uid, None)
        admin_sessions[uid] = now_m + ADMIN_SESSION_TTL_SEC
        await state.clear()
        logger.info("Пользователь %s вошёл в админ-панель по паролю.", uid)

        await safe_send_message(
            bot,
            message.chat.id,
            "✅ Доступ разрешён.",
            reply_markup=build_admin_panel_keyboard(),
        )

        if ADMIN_ID > 0 and uid != ADMIN_ID:
            uname = f"@{esc(message.from_user.username)}" if message.from_user.username else "без username"
            await notify_owner_only(
                bot,
                f"🔑 Вход в админ-панель по паролю: <b>{esc(message.from_user.full_name)}</b> "
                f"(ID: <code>{uid}</code>, {uname})",
            )
    else:
        fails.append(now_m)
        admin_failed_attempts[uid] = fails
        left = max(0, ADMIN_MAX_FAILED_ATTEMPTS - len(fails))
        if left == 0:
            await state.clear()
            await safe_send_message(bot, message.chat.id, "⛔ Вход заблокирован на 10 минут.")
        else:
            await safe_send_message(bot, message.chat.id, f"❌ Неверный пароль. Осталось попыток: {left}.")


@router.message(Command("backup"))
async def cmd_backup(message: Message, bot: Bot) -> None:
    assert message.from_user is not None
    if not is_admin_authenticated(message.from_user.id):
        return
    sent = await send_db_backup_to_admin(bot, reason="команда /backup")
    await safe_send_message(bot, message.chat.id, "✅ Бэкап отправлен администратору." if sent else "❌ Не удалось создать бэкап.")


@router.message(Command("restore"))
async def cmd_restore(message: Message, bot: Bot) -> None:
    assert message.from_user is not None
    if not is_admin_authenticated(message.from_user.id):
        return
    reply_doc = message.reply_to_message.document if message.reply_to_message else None
    if not reply_doc or not (reply_doc.file_name or "").endswith(".db"):
        await safe_send_message(bot, message.chat.id, "Ответьте командой /restore на сообщение с файлом *.db.")
        return

    tmp_fd, tmp_name = tempfile.mkstemp(suffix=".db", prefix="yoldosh_restore_")
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)

    try:
        tg_file = await bot.get_file(reply_doc.file_id)
        assert tg_file.file_path is not None
        await bot.download_file(tg_file.file_path, destination=str(tmp_path))

        def _check_and_apply() -> bool:
            with sqlite3.connect(str(tmp_path)) as chk:
                row = chk.execute("PRAGMA integrity_check;").fetchone()
                if not row or str(row[0]).lower() != "ok":
                    return False
                with _connect_sync() as dst:
                    chk.backup(dst)
            return True

        ok = await asyncio.to_thread(_check_and_apply)
        await safe_send_message(
            bot,
            message.chat.id,
            "✅ База данных успешно восстановлена из файла." if ok else "❌ Файл повреждён, восстановление отменено.",
        )
    except Exception as exc:
        logger.warning("Ошибка восстановления БД: %s", exc)
        await safe_send_message(bot, message.chat.id, "❌ Ошибка при восстановлении базы данных.")
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


@router.callback_query(F.data.startswith("adm_verif_"))
async def cb_admin_verif(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    if not is_admin_authenticated(callback.from_user.id):
        return
    parts = callback.data.split("_")
    if len(parts) < 4:
        return
    decision = parts[2]
    target_uid = int(parts[3])
    ver_val = 1 if decision == "ok" else 0
    await db_execute("UPDATE users SET verified = ?, role = 'driver' WHERE user_id = ?", (ver_val, target_uid))
    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
    target_user = await get_user(target_uid)
    t_lang = get_lang(target_user)
    msg = (
        "✅ Ваш аккаунт водителя верифицирован! Теперь вам доступны свободные заказы."
        if ver_val == 1
        else "❌ Заявка на верификацию водителя отклонена."
    )
    await safe_send_message(bot, target_uid, msg)
    await safe_send_message(bot, callback.from_user.id, f"Статус верификации {target_uid} обновлён ({t_lang}).")


@router.callback_query(F.data.startswith("adm_topup_"))
async def cb_admin_topup(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    if not is_admin_authenticated(callback.from_user.id):
        return
    parts = callback.data.split("_")
    if len(parts) < 4:
        return
    decision = parts[2]
    target_uid = int(parts[3])
    amount = float(parts[4]) if len(parts) > 4 else 0.0

    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass

    if decision == "ok" and amount > 0:
        await db_execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, target_uid))
        await safe_send_message(bot, target_uid, f"💳 Ваш баланс пополнен на <b>{amount:,.0f} сум</b>.")
        await safe_send_message(bot, callback.from_user.id, f"✅ Начислено {amount:,.0f} сум пользователю {target_uid}.")
    else:
        await safe_send_message(bot, target_uid, "❌ Заявка на пополнение баланса отклонена.")
        await safe_send_message(bot, callback.from_user.id, f"❌ Пополнение для {target_uid} отклонено.")


@router.callback_query(F.data == "adm_stats")
async def cb_adm_stats(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    if not is_admin_authenticated(callback.from_user.id):
        await safe_send_message(bot, callback.from_user.id, "🔐 Сначала войдите в админ-панель через /admin.")
        return

    total_row = await db_fetchone("SELECT COUNT(*) AS c FROM users WHERE is_deleted = 0")
    pax_row = await db_fetchone(
        "SELECT COUNT(*) AS c FROM users WHERE is_deleted = 0 AND COALESCE(role, 'passenger') != 'driver'"
    )
    drv_row = await db_fetchone(
        "SELECT COUNT(*) AS c FROM users WHERE is_deleted = 0 AND role = 'driver'"
    )
    ver_drv_row = await db_fetchone(
        "SELECT COUNT(*) AS c FROM users WHERE is_deleted = 0 AND role = 'driver' AND verified = 1"
    )
    o_row = await db_fetchone("SELECT COUNT(*) AS c FROM orders")
    c_row = await db_fetchone(
        "SELECT COUNT(*) AS c, COALESCE(SUM(commission), 0) AS comm FROM orders WHERE status = 'completed'"
    )

    stats_text = (
        "📊 <b>Статистика Yo'ldosh Taxi</b>\n\n"
        f"👥 Всего пользователей: <b>{(total_row or {}).get('c', 0)}</b>\n"
        f"🧳 Пассажиров: <b>{(pax_row or {}).get('c', 0)}</b>\n"
        f"🚕 Водителей: <b>{(drv_row or {}).get('c', 0)}</b> "
        f"(верифицировано: <b>{(ver_drv_row or {}).get('c', 0)}</b>)\n\n"
        f"📦 Всего заказов: <b>{(o_row or {}).get('c', 0)}</b>\n"
        f"✅ Завершено поездок: <b>{(c_row or {}).get('c', 0)}</b>\n"
        f"💸 Сумма комиссий: <b>{float((c_row or {}).get('comm') or 0.0):,.0f} сум</b>"
    )
    await safe_send_message(bot, callback.from_user.id, stats_text, reply_markup=build_admin_panel_keyboard())


@router.callback_query(F.data.startswith("adm_users_"))
async def cb_adm_users_page(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    if not is_admin_authenticated(callback.from_user.id):
        await safe_send_message(bot, callback.from_user.id, "🔐 Сначала войдите в админ-панель через /admin.")
        return

    page_str = callback.data.removeprefix("adm_users_")
    page = int(page_str) if page_str.isdigit() else 0
    page_size = 10
    offset = page * page_size

    users = await db_fetchall(
        """
        SELECT user_id, username, full_name, phone, role, balance, verified
        FROM users
        WHERE is_deleted = 0
        ORDER BY user_id DESC
        LIMIT ? OFFSET ?
        """,
        (page_size, offset),
    )
    total_row = await db_fetchone("SELECT COUNT(*) AS c FROM users WHERE is_deleted = 0")
    total_cnt = int((total_row or {}).get("c") or 0)

    if not users:
        await safe_send_message(bot, callback.from_user.id, "Пользователей не найдено.", reply_markup=build_admin_panel_keyboard())
        return

    lines = [f"👥 <b>Пользователи (стр. {page + 1}, всего {total_cnt}):</b>\n"]
    dm_buttons: list[InlineKeyboardButton] = []
    for u in users:
        role_badge = "🚕 Водитель" if u.get("role") == "driver" else "🧳 Пассажир"
        ver_badge = " ✅" if u.get("role") == "driver" and u.get("verified") else ""
        uname = f" (@{esc(u['username'])})" if u.get("username") else ""
        lines.append(
            f"• <code>{u['user_id']}</code> — <b>{esc(u.get('full_name') or 'Без имени')}</b>{uname}\n"
            f"  {role_badge}{ver_badge} | Тел: <code>{esc(u.get('phone') or '—')}</code> | "
            f"Баланс: <b>{float(u.get('balance') or 0.0):,.0f}</b>"
        )
        dm_buttons.append(
            InlineKeyboardButton(text=f"✉️ {u['user_id']}", callback_data=f"adm_dm_to_{u['user_id']}")
        )

    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(dm_buttons), 2):
        rows.append(dm_buttons[i : i + 2])

    paging_row: list[InlineKeyboardButton] = []
    if page > 0:
        paging_row.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"adm_users_{page - 1}"))
    if offset + len(users) < total_cnt:
        paging_row.append(InlineKeyboardButton(text="Далее ➡️", callback_data=f"adm_users_{page + 1}"))
    if paging_row:
        rows.append(paging_row)
    rows.append([InlineKeyboardButton(text="🛠 В меню админки", callback_data="adm_back_menu")])

    await safe_send_message(bot, callback.from_user.id, "\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data == "adm_back_menu")
async def cb_adm_back_menu(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    if not is_admin_authenticated(callback.from_user.id):
        return
    await safe_send_message(bot, callback.from_user.id, "🛠 <b>Админ-панель Yo'ldosh Taxi</b>", reply_markup=build_admin_panel_keyboard())


@router.callback_query(F.data == "adm_dm_user")
async def cb_adm_dm_user(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    if not is_admin_authenticated(callback.from_user.id):
        await safe_send_message(bot, callback.from_user.id, "🔐 Сначала войдите в админ-панель через /admin.")
        return
    await state.set_state(AdminStates.waiting_for_dm_target)
    await safe_send_message(
        bot,
        callback.from_user.id,
        "Введите Telegram ID пользователя, которому хотите написать личное сообщение:",
        reply_markup=build_cancel_only_keyboard("ru"),
    )


@router.callback_query(F.data.startswith("adm_dm_to_"))
async def cb_adm_dm_to_id(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    if not is_admin_authenticated(callback.from_user.id):
        return
    target_uid = int(callback.data.removeprefix("adm_dm_to_"))
    target_user = await get_user(target_uid)
    if not target_user:
        await safe_send_message(bot, callback.from_user.id, "Пользователь не найден.")
        return
    await state.set_state(AdminStates.waiting_for_dm_text)
    await state.update_data(dm_target_uid=target_uid)
    await safe_send_message(
        bot,
        callback.from_user.id,
        f"Напишите личное сообщение для <b>{esc(target_user.get('full_name') or '—')}</b> (ID: <code>{target_uid}</code>):",
        reply_markup=build_cancel_only_keyboard("ru"),
    )


@router.message(AdminStates.waiting_for_dm_target)
async def adm_dm_target(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    if not is_admin_authenticated(message.from_user.id):
        return
    if _is_cancel_cmd(message):
        await state.clear()
        await safe_send_message(bot, message.chat.id, "Отменено.", reply_markup=build_admin_panel_keyboard())
        return
    if not message.text or not message.text.strip().isdigit():
        await safe_send_message(bot, message.chat.id, "Введите числовой Telegram ID пользователя:")
        return
    target_uid = int(message.text.strip())
    target_user = await get_user(target_uid)
    if not target_user:
        await safe_send_message(bot, message.chat.id, "Пользователь с таким ID не найден в базе.")
        return
    await state.update_data(dm_target_uid=target_uid)
    await state.set_state(AdminStates.waiting_for_dm_text)
    await safe_send_message(
        bot,
        message.chat.id,
        f"Введите текст сообщения для пользователя <code>{target_uid}</code> ({esc(target_user.get('full_name') or '—')}):",
    )


@router.message(AdminStates.waiting_for_dm_text)
async def adm_dm_send_text(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    if not is_admin_authenticated(message.from_user.id):
        return
    if _is_cancel_cmd(message):
        await state.clear()
        await safe_send_message(bot, message.chat.id, "Отменено.", reply_markup=build_admin_panel_keyboard())
        return
    text_body = (message.text or "").strip()
    if not text_body:
        await safe_send_message(bot, message.chat.id, "Введите непустое сообщение.")
        return
    data = await state.get_data()
    target_uid = int(data.get("dm_target_uid") or 0)
    await state.clear()

    delivered = await safe_send_message(
        bot,
        target_uid,
        f"📩 <b>Сообщение от поддержки / администрации Yo'ldosh Taxi:</b>\n\n{esc(text_body)}",
    )
    status_msg = (
        f"✅ Сообщение доставлено пользователю <code>{target_uid}</code>."
        if delivered
        else f"❌ Не удалось доставить сообщение пользователю <code>{target_uid}</code> (возможно, бот заблокирован)."
    )
    await safe_send_message(bot, message.chat.id, status_msg, reply_markup=build_admin_panel_keyboard())


@router.callback_query(F.data == "adm_add_promo")
async def cb_adm_add_promo(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    if not is_admin_authenticated(callback.from_user.id):
        return
    await state.set_state(AdminStates.waiting_for_promo_code)
    await safe_send_message(bot, callback.from_user.id, "Введите код промокода (например, LUNE15):")


@router.message(AdminStates.waiting_for_promo_code)
async def adm_promo_code(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    if not is_admin_authenticated(message.from_user.id):
        return
    code = (message.text or "").strip().upper()
    if len(code) < 2 or len(code) > 32:
        await safe_send_message(bot, message.chat.id, "Введите корректный код промокода (2–32 символа):")
        return
    await state.update_data(new_promo_code=code)
    await state.set_state(AdminStates.waiting_for_promo_discount)
    await safe_send_message(bot, message.chat.id, "Введите размер скидки в процентах (от 1 до 90):")


@router.message(AdminStates.waiting_for_promo_discount)
async def adm_promo_discount(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    if not is_admin_authenticated(message.from_user.id):
        return
    try:
        disc = float((message.text or "").replace(",", ".").strip())
    except ValueError:
        await safe_send_message(bot, message.chat.id, "Введите число от 1 до 90:")
        return
    if disc < 1 or disc > 90:
        await safe_send_message(bot, message.chat.id, "Скидка должна быть от 1 до 90%:")
        return
    data = await state.get_data()
    code = str(data.get("new_promo_code") or "")
    await state.clear()
    await db_execute(
        """
        INSERT INTO promos (code, discount, is_active, created_at)
        VALUES (?, ?, 1, ?)
        ON CONFLICT(code) DO UPDATE SET discount = excluded.discount, is_active = 1
        """,
        (code, disc, _now_iso()),
    )
    await safe_send_message(
        bot,
        message.chat.id,
        f"✅ Промокод <b>{esc(code)}</b> сохранён (скидка {disc:.0f}%).",
        reply_markup=build_admin_panel_keyboard(),
    )


@router.callback_query(F.data == "adm_list_promos")
async def cb_adm_list_promos(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    if not is_admin_authenticated(callback.from_user.id):
        return
    promos = await db_fetchall("SELECT code, discount, is_active FROM promos ORDER BY code ASC")
    if not promos:
        await safe_send_message(bot, callback.from_user.id, "Промокодов пока нет.")
        return
    lines = ["🎟 <b>Промокоды:</b>"]
    for p in promos:
        st = "активен" if p.get("is_active") else "выкл"
        lines.append(f"• <code>{esc(p['code'])}</code> — {float(p['discount']):.0f}% ({st})")
    await safe_send_message(bot, callback.from_user.id, "\n".join(lines))


@router.callback_query(F.data == "adm_edit_balance")
async def cb_adm_edit_balance(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    if not is_admin_authenticated(callback.from_user.id):
        return
    await state.set_state(AdminStates.waiting_for_balance_target)
    await safe_send_message(bot, callback.from_user.id, "Введите Telegram ID пользователя:")


@router.message(AdminStates.waiting_for_balance_target)
async def adm_balance_target(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    if not is_admin_authenticated(message.from_user.id):
        return
    if not message.text or not message.text.strip().isdigit():
        await safe_send_message(bot, message.chat.id, "Введите числовой ID пользователя:")
        return
    uid = int(message.text.strip())
    u = await get_user(uid)
    if not u:
        await safe_send_message(bot, message.chat.id, "Пользователь не найден.")
        return
    await state.update_data(bal_target_uid=uid)
    await state.set_state(AdminStates.waiting_for_balance_delta)
    await safe_send_message(
        bot,
        message.chat.id,
        f"Текущий баланс {uid}: <b>{float(u.get('balance') or 0.0):,.0f} сум</b>.\n"
        "Введите изменение баланса (например, 50000 или -10000):",
    )


@router.message(AdminStates.waiting_for_balance_delta)
async def adm_balance_delta(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    if not is_admin_authenticated(message.from_user.id):
        return
    try:
        delta = float((message.text or "").replace(" ", "").replace(",", ".").strip())
    except ValueError:
        await safe_send_message(bot, message.chat.id, "Введите корректное число:")
        return
    data = await state.get_data()
    uid = int(data.get("bal_target_uid") or 0)
    await state.clear()
    await db_execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (delta, uid))
    u = await get_user(uid)
    new_bal = float((u or {}).get("balance") or 0.0)
    await safe_send_message(
        bot,
        message.chat.id,
        f"✅ Баланс пользователя {uid} обновлён. Новый баланс: <b>{new_bal:,.0f} сум</b>.",
        reply_markup=build_admin_panel_keyboard(),
    )


@router.callback_query(F.data == "adm_broadcast")
async def cb_adm_broadcast(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    if not is_admin_authenticated(callback.from_user.id):
        return
    await state.set_state(AdminStates.waiting_for_broadcast_text)
    await safe_send_message(bot, callback.from_user.id, "Введите текст рассылки для всех пользователей:")


@router.message(AdminStates.waiting_for_broadcast_text)
async def adm_broadcast_send(message: Message, state: FSMContext, bot: Bot) -> None:
    assert message.from_user is not None
    if not is_admin_authenticated(message.from_user.id):
        return
    text_body = (message.text or "").strip()
    await state.clear()
    if not text_body:
        await safe_send_message(bot, message.chat.id, "Пустое сообщение не отправлено.")
        return

    users = await db_fetchall("SELECT user_id FROM users WHERE is_deleted = 0")
    sent_cnt = 0
    for u in users:
        ok = await safe_send_message(bot, int(u["user_id"]), esc(text_body))
        if ok:
            sent_cnt += 1
        await asyncio.sleep(0.05)

    await safe_send_message(
        bot,
        message.chat.id,
        f"📢 Рассылка завершена. Доставлено: <b>{sent_cnt}</b> из {len(users)}.",
        reply_markup=build_admin_panel_keyboard(),
    )


@router.callback_query(F.data == "adm_backup")
async def cb_adm_backup(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    assert callback.from_user is not None
    if not is_admin_authenticated(callback.from_user.id):
        return
    sent = await send_db_backup_to_admin(bot, reason="кнопка админ-панели")
    await safe_send_message(bot, callback.from_user.id, "✅ Бэкап отправлен администратору." if sent else "❌ Ошибка бэкапа.")

# ==============================================================================
# 8. ФОНОВЫЕ ЗАДАЧИ, ВЕБ-СЕРВЕР AIOHTTP И ЗАПУСК
# ==============================================================================

async def cleanup_stale_orders_loop(bot: Bot) -> None:
    while True:
        await asyncio.sleep(300)
        try:
            stale = await db_fetchall(
                """
                SELECT order_id, passenger_id, created_at
                FROM orders
                WHERE status = 'pending' AND is_scheduled = 0
                """
            )
            now_ts = datetime.now(timezone.utc).timestamp()
            now_iso = _now_iso()
            for row in stale:
                try:
                    created_ts = datetime.fromisoformat(row["created_at"]).timestamp()
                except Exception:
                    continue
                if now_ts - created_ts >= PENDING_ORDER_TIMEOUT_SEC:
                    oid = int(row["order_id"])

                    def _cancel_one(target_oid: int = oid) -> bool:
                        with _connect_sync() as conn:
                            cur = conn.execute(
                                "UPDATE orders SET status = 'cancelled', updated_at = ? WHERE order_id = ? AND status = 'pending'",
                                (now_iso, target_oid),
                            )
                            conn.commit()
                            return cur.rowcount > 0

                    if await asyncio.to_thread(_cancel_one):
                        await release_promo_usage_for_order(oid)
                        pax = await get_user(int(row["passenger_id"]))
                        p_lang = get_lang(pax)
                        await safe_send_message(
                            bot,
                            int(row["passenger_id"]),
                            tr(p_lang, "order_cancelled_by_passenger", order_id=oid),
                        )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Ошибка в фоновой задаче очистки заказов: %s", exc)


async def periodic_backup_loop(bot: Bot) -> None:
    await asyncio.sleep(15)
    await send_db_backup_to_admin(bot, reason="старт сервиса")
    while True:
        await asyncio.sleep(BACKUP_INTERVAL_SEC)
        try:
            await send_db_backup_to_admin(bot, reason="периодический бэкап (6ч)")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Ошибка периодического бэкапа: %s", exc)


async def start_health_server() -> web.AppRunner:
    async def health_handler(_request: web.Request) -> web.Response:
        return web.Response(text="OK", status=200)

    app = web.Application()
    app.router.add_get("/", health_handler)
    app.router.add_get("/health", health_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=PORT)
    await site.start()
    logger.info("Веб-сервер aiohttp запущен на 0.0.0.0:%s", PORT)
    return runner


async def register_bot_commands(bot: Bot) -> None:
    user_cmds = [
        BotCommand(command="start", description="Запуск бота"),
        BotCommand(command="help", description="Справка"),
        BotCommand(command="cancel", description="Отменить текущее действие"),
        BotCommand(command="admin", description="Вход в админ-панель"),
    ]
    await bot.set_my_commands(user_cmds, scope=BotCommandScopeDefault())

    if ADMIN_ID > 0:
        admin_cmds = user_cmds + [
            BotCommand(command="backup", description="Бэкап базы данных"),
            BotCommand(command="restore", description="Восстановить БД из файла"),
        ]
        try:
            await bot.set_my_commands(admin_cmds, scope=BotCommandScopeChat(chat_id=ADMIN_ID))
        except Exception as exc:
            logger.warning("Не удалось установить команды для ADMIN_ID: %s", exc)


async def main() -> None:
    await asyncio.to_thread(init_db_sync)

    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    await register_bot_commands(bot)
    web_runner = await start_health_server()
    cleanup_task = asyncio.create_task(cleanup_stale_orders_loop(bot))
    backup_task = asyncio.create_task(periodic_backup_loop(bot))

    try:
        logger.info("Запуск polling Yo'ldosh Taxi...")
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        logger.info("Остановка фоновых задач и освобождение ресурсов...")
        for task in (cleanup_task, backup_task):
            task.cancel()
        await asyncio.gather(cleanup_task, backup_task, return_exceptions=True)
        await web_runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
