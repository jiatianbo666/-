"""
压力处方生成 API
"""

from typing import Annotated
from datetime import date, datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, and_

from app.models.sqlite_user import User
from app.models.calendar_note import CalendarNote
from app.models.sleep import SleepEntry
from app.models.mood import MoodEntry
from app.services.sqlite_auth import get_current_active_user
from app.db.sqlite_database import get_database
from app.routers.calendar_notes import calculate_stress_score
from app.services.stress_analysis import (
    analyze_stress_sources,
    generate_stress_prescription_stream,
    generate_dual_track_support_with_deepseek
)

router = APIRouter()


@router.post("/generate")
async def generate_prescription(
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: AsyncSession = Depends(get_database)
):
    """
    生成压力处方（流式输出）
    
    分析四个压力来源：
    1. DDL 任务压力
    2. 睡眠不足压力
    3. 考研倒计时焦虑
    4. 心理情绪压力
    """
    try:
        # 1. 获取 DDL 平均紧张分数（最近 7 天有任务的）
        today = date.today()
        result = await db.execute(
            select(func.avg(CalendarNote.stress_score))
            .where(
                and_(
                    CalendarNote.user_id == current_user.id,
                    CalendarNote.stress_score > 0,
                    CalendarNote.note_date >= today
                )
            )
        )
        avg_ddl_score = result.scalar() or 0
        
        # 2. 获取最近的睡眠时长
        result = await db.execute(
            select(SleepEntry)
            .where(SleepEntry.user_id == current_user.id)
            .order_by(SleepEntry.created_at.desc())
            .limit(1)
        )
        sleep_entry = result.scalar_one_or_none()
        sleep_hours = sleep_entry.sleep_hours if sleep_entry else None
        
        # 3. 计算距离考研天数
        if current_user.exam_date:
            days_until_exam = (current_user.exam_date.date() - today).days
        else:
            days_until_exam = 365  # 默认一年
        
        # 4. 获取最近的情绪压力等级
        result = await db.execute(
            select(MoodEntry)
            .where(MoodEntry.user_id == current_user.id)
            .order_by(MoodEntry.created_at.desc())
            .limit(1)
        )
        mood_entry = result.scalar_one_or_none()
        recent_mood_stress = mood_entry.stress_level if mood_entry else None
        
        # 5. 分析压力来源
        stress_analysis = await analyze_stress_sources(
            ddl_score=avg_ddl_score,
            sleep_hours=sleep_hours,
            days_until_exam=days_until_exam,
            recent_mood_stress=recent_mood_stress
        )

        # 6. 读取未来 DDL 分布，供双轨建议生成“具体的DDL挪动规划”
        window_end = today + timedelta(days=14)
        query_start = today - timedelta(days=60)
        ddl_query_result = await db.execute(
            select(CalendarNote).where(
                and_(
                    CalendarNote.user_id == current_user.id,
                    CalendarNote.ddl_date.isnot(None),
                    CalendarNote.ddl_date >= query_start,
                    CalendarNote.ddl_date <= window_end,
                    CalendarNote.progress < 100
                )
            )
        )
        ddl_notes = ddl_query_result.scalars().all()

        # 只保留关键字段，且基于“当前日期”重算 stress_score，保证结果新鲜
        normalized_notes = []
        for n in ddl_notes:
            from_date = n.ddl_date
            if not from_date:
                continue
            stress = calculate_stress_score(from_date, today, n.progress)
            normalized_notes.append({
                "note_text": (n.note_text or "").strip() or "未命名DDL",
                "from_date": from_date,
                "progress": n.progress or 0,
                "stress_score": stress
            })

        days_range = [today + timedelta(days=i) for i in range(0, (window_end - today).days + 1)]

        # 固定取接下来三天做“任务多/任务少”对比
        next3_days = []
        for i in range(0, min(3, len(days_range))):
            d = days_range[i]
            tasks = [x["note_text"] for x in normalized_notes if x["from_date"] == d]
            stress_scores = [x["stress_score"] for x in normalized_notes if x["from_date"] == d]
            next3_days.append({
                "date": d.isoformat(),
                "count": len(tasks),
                "tasks": tasks[:3],
                "stress_max": max(stress_scores) if stress_scores else 0
            })

        # 后续取“相对轻松的天”：按 (任务数, 压力最大值, 距离今天) 升序取前3天
        rest_days = []
        for d in days_range[3:]:
            tasks = [x["note_text"] for x in normalized_notes if x["from_date"] == d]
            stress_scores = [x["stress_score"] for x in normalized_notes if x["from_date"] == d]
            rest_days.append({
                "date": d.isoformat(),
                "count": len(tasks),
                "tasks": tasks[:3],
                "stress_max": max(stress_scores) if stress_scores else 0
            })
        rest_days_sorted = sorted(rest_days, key=lambda d: (d["count"], d["stress_max"], d["date"]))
        light_days = rest_days_sorted[:3]

        # 优先选择“最需要挪动的那条”：从已经过期但未完成的DDL里找压力最高的
        overdue = [x for x in normalized_notes if x["from_date"] < today]
        if overdue:
            task_to_move = max(overdue, key=lambda x: x["stress_score"])
        else:
            # 没有过期时：从接下来三天中压力最高的一条作为“平衡对象”
            upcoming = [x for x in normalized_notes if today <= x["from_date"] <= (today + timedelta(days=2))]
            if upcoming:
                task_to_move = max(upcoming, key=lambda x: x["stress_score"])
            else:
                # 如果接下来三天都没任务，仍然从后续最紧张的DDL里选一条“搬入”到轻松窗口
                task_to_move = max(normalized_notes, key=lambda x: x["stress_score"]) if normalized_notes else None

        # 推荐目标日期：从后续窗口里找“任务数最少且压力更低”的一天，且别太远
        recommended_target_date = None
        if task_to_move:
            from_d = task_to_move["from_date"]
            candidates = []
            for d_obj in next3_days + light_days:
                pass
            for d in days_range:
                if d == from_d:
                    continue
                tasks = [x["note_text"] for x in normalized_notes if x["from_date"] == d]
                stress_scores = [x["stress_score"] for x in normalized_notes if x["from_date"] == d]
                if not tasks and d < today:
                    continue
                count = len(tasks)
                stress_max = max(stress_scores) if stress_scores else 0
                distance = (d - today).days
                # 任务数与压力权重更大，距离做轻微惩罚
                score = count * 100 + stress_max + distance * 3
                candidates.append((score, d.isoformat(), count))
            if candidates:
                candidates.sort(key=lambda x: x[0])
                recommended_target_date = candidates[0][1]

        ddl_context = {
            "next3_days": next3_days,
            "light_days": light_days,
            "task_to_move": {
                "note_text": task_to_move["note_text"] if task_to_move else None,
                "from_date": task_to_move["from_date"].isoformat() if task_to_move else None
            },
            "recommended_target_date": recommended_target_date
        }

        # 7. 额外生成双轨支持信息（仅展示文案，不写回数据库）
        dual_track_data = await generate_dual_track_support_with_deepseek(
            stress_analysis=stress_analysis,
            days_until_exam=days_until_exam,
            user_info={'username': current_user.username},
            ddl_context=ddl_context
        )

        # 8. DG6: 休息羞耻防护（仅 high 才返回给前端）
        should_break = False
        anti_guilt_level = "normal"
        next3_total_count = sum(d.get("count", 0) for d in next3_days)
        if sleep_hours is not None and sleep_hours < 6 and stress_analysis['total_score'] > 70:
            should_break = True
            anti_guilt_level = "high"
        elif recent_mood_stress is not None and recent_mood_stress >= 8 and days_until_exam <= 120:
            should_break = True
            anti_guilt_level = "high"
        elif stress_analysis['total_score'] > 60 or next3_total_count >= 3 or avg_ddl_score >= 55:
            anti_guilt_level = "elevated"

        rest_prescription = None
        micro_win_tasks = []
        if anti_guilt_level in ("elevated", "high"):
            micro_win_tasks = [
                "回顾1道你最近做对的简单题，并写下1句解题关键点",
                "整理今天最熟悉的1页笔记，只标出3个关键词",
                "完成10分钟超轻量复习（只看已掌握内容）"
            ]
            if days_until_exam <= 120:
                micro_win_tasks[2] = "做3道你把握最高的基础题，目标是快速建立手感"

            rest_prescription = {
                "should_break": should_break,
                "break_minutes": 10 if anti_guilt_level == "high" else 5,
                "break_reason": "你最近真的很辛苦了，系统检测到压力和疲劳叠加，先缓一缓会更有助于稳住状态。" if anti_guilt_level == "high" else "你最近任务有点密，先短暂休息一下，再回来会更容易进入专注。",
                "break_script": "这不是你在偷懒，而是一次被允许、也很有必要的恢复。你已经很努力了，休息几分钟是在保护接下来的学习效率。"
            }
        
        # 9. 使用 DeepSeek 生成压力处方（流式）
        async def stream_generator():
            # 先发送压力分析数据
            import json
            analysis_data = {
                'type': 'analysis',
                'data': {
                    'total_score': stress_analysis['total_score'],
                    'main_sources': stress_analysis['main_sources'],
                    'ddl_score': avg_ddl_score,
                    'sleep_hours': sleep_hours,
                    'days_until_exam': days_until_exam,
                    'mood_stress': recent_mood_stress,
                    'persona': dual_track_data.get('persona'),
                    'empathy_message': dual_track_data.get('empathy_message'),
                    'ddl_plan': dual_track_data.get('ddl_plan'),
                    'rest_prescription': rest_prescription,
                    'micro_win_tasks': micro_win_tasks,
                    'anti_guilt_level': anti_guilt_level
                }
            }
            yield f"data: {json.dumps(analysis_data, ensure_ascii=False)}\n\n"
            
            # 然后流式输出 AI 生成的处方
            async for chunk in generate_stress_prescription_stream(
                stress_analysis,
                user_info={'username': current_user.username}
            ):
                prescription_data = {
                    'type': 'prescription',
                    'content': chunk
                }
                yield f"data: {json.dumps(prescription_data, ensure_ascii=False)}\n\n"
            
            # 发送结束标记
            yield "data: [DONE]\n\n"
        
        return StreamingResponse(
            stream_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no"
            }
        )
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"生成压力处方失败: {str(e)}")
