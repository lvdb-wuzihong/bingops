"""Notifier：变更事件飞书私聊通知（事务提交后 fire-and-forget）。"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core import feishu_bot
from bingops.core.config import settings
from bingops.models.change.request import ChangeRequest
from bingops.models.user import User

logger = logging.getLogger(f"bingops.{__name__}")

_notify_tasks: set[asyncio.Task] = set()


def _lark_md(content: str) -> dict:
    return {"tag": "lark_md", "content": content}


def _build_card(
    title: str, content: str, *, template: str = "blue", change_id: int | None = None,
) -> dict:
    elements: list[dict] = [{"tag": "div", "text": _lark_md(content)}]
    base_url = (settings.change_notify_web_base_url or "").rstrip("/")
    if change_id is not None and base_url:
        elements.append({"tag": "hr"})
        elements.append({
            "tag": "action",
            "actions": [{
                "tag": "button",
                "text": {"tag": "plain_text", "content": "查看变更"},
                "type": "primary",
                "url": f"{base_url}/{change_id}",
            }],
        })
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": template,
        },
        "elements": elements,
    }


async def notify_user(
    session: AsyncSession,
    *,
    user_id: int | None,
    title: str,
    content: str,
    template: str = "blue",
    change_id: int | None = None,
    scene: str = "change",
) -> None:
    """向指定用户发送飞书私聊卡片（总闸关闭/无飞书身份时跳过）。"""
    if not settings.change_notify_enabled or user_id is None:
        return
    user = await session.get(User, user_id)
    if user is None or not user.feishu_open_id:
        logger.info(
            "Change notify skipped: recipient has no feishu identity",
            extra={"user_id": user_id, "change_id": change_id, "scene": scene},
        )
        return
    open_id = user.feishu_open_id
    card = _build_card(title, content, template=template, change_id=change_id)

    async def _send() -> None:
        try:
            await feishu_bot.send_interactive(open_id, card)
        except Exception:
            logger.exception(
                "Change notify failed",
                extra={"change_id": change_id, "scene": scene},
            )

    task = asyncio.create_task(_send(), name=f"change-notify-{scene}-{change_id}")
    _notify_tasks.add(task)
    task.add_done_callback(_notify_tasks.discard)


async def notify_change_creator(
    session: AsyncSession,
    change: ChangeRequest,
    *,
    title: str,
    content: str,
    template: str = "blue",
    scene: str = "change",
) -> None:
    """通知变更创建人（调用方须在事务 commit 之后调用）。"""
    await notify_user(
        session,
        user_id=change.creator_id,
        title=title,
        content=content,
        template=template,
        change_id=change.id,
        scene=scene,
    )
