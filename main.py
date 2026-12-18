import asyncio
import logging
import os
from aiogram import Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from app.config import BOT_CONSTRUCTOR_ENABLED, BOT_TOKEN
from app.handlers import user_flow, admin
from app.multi.handlers import router as constructor_router
from app.multi.routing import EventChatMiddleware, RoutingBot, register_bot
from app.multi.runtime import MirrorHub, set_hub
from app.services.postgres_store import PostgresDocumentStore
from app.services.users import UserService
from app.services.reviews import ReviewsService
from datetime import datetime, timedelta
import random

# Настройка логирования
logging.basicConfig(level=logging.INFO)

def make_bot(token: str) -> RoutingBot:
    return RoutingBot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))


async def order_expiration_worker(bot: RoutingBot):
    try:
        while True:
            try:
                users_ids = UserService.get_all_users()
                now = datetime.now()
                for uid in users_ids:
                    order = UserService.get_active_order(uid)
                    if order:
                        try:
                            order_time = datetime.strptime(order['timestamp'], "%Y-%m-%d %H:%M:%S")
                            if now - order_time > timedelta(minutes=20):
                                UserService.remove_active_order(uid)
                                try:
                                    await bot.send_message(uid, "⏳ <b>Время истекло</b>\nВаш заказ был автоматически отменен (истекли 20 минут).")
                                except Exception:
                                    pass
                        except ValueError:
                             pass
            except Exception as e:
                logging.error(f"Error in expiration worker: {e}")

            await asyncio.sleep(60)
    except asyncio.CancelledError:
        logging.info("Order expiration worker stopped")
        raise

async def main():
    if not BOT_TOKEN:
        print("Ошибка: Не задан токен бота в .env файле.")
        return

    PostgresDocumentStore.initialize()

    bot = make_bot(BOT_TOKEN)
    register_bot(bot, primary=True)
    dp = Dispatcher()
    dp.update.middleware(EventChatMiddleware())
    hub = MirrorHub(dp, bot, make_bot, mirrors_enabled=BOT_CONSTRUCTOR_ENABLED)
    set_hub(hub)
    worker_task = None
    leader_task = None

    try:
        worker_task = asyncio.create_task(order_expiration_worker(bot))
        leader_task = asyncio.create_task(hub.leader_loop())

        # Регистрация роутеров
        # Сначала админка (чтобы команды типа /admin работали везде)
        dp.include_router(admin.router)
        dp.include_router(constructor_router)
        dp.include_router(user_flow.router)

        deployment_commit = (
            os.getenv("RAILWAY_GIT_COMMIT_SHA")
            or os.getenv("RENDER_GIT_COMMIT")
            or "unknown"
        )
        deployment_service = (
            os.getenv("RAILWAY_SERVICE_NAME")
            or os.getenv("RENDER_SERVICE_NAME")
            or "local"
        )
        storage_backend = "postgres" if PostgresDocumentStore.is_enabled() else "json-fallback"
        print(
            f"✅ Бот запущен... service={deployment_service} "
            f"commit={deployment_commit} storage={storage_backend}"
        )
        print("[GeoDebug] build marker: geo-no-gpt-landmarks-v2")
        await bot.delete_webhook(drop_pending_updates=True)
        await hub.run()
    finally:
        if leader_task is not None:
            leader_task.cancel()
        if worker_task is not None:
            worker_task.cancel()
        for task in (leader_task, worker_task):
            if task is None:
                continue
            try:
                await task
            except asyncio.CancelledError:
                pass
        await hub.close()
        set_hub(None)
        await bot.session.close()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Бот остановлен")
