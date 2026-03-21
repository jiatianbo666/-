"""
压力分析服务
使用 DeepSeek AI 分析用户的压力来源并提供建议
"""

from typing import Dict, List, Optional, Any
from datetime import date, datetime
import httpx
import json
from app.core.config import settings


async def analyze_stress_sources(
    ddl_score: float,
    sleep_hours: Optional[float],
    days_until_exam: int,
    recent_mood_stress: Optional[int]
) -> Dict[str, Any]:
    """
    分析压力来源
    
    参数:
        ddl_score: DDL 平均紧张分数 (0-100)
        sleep_hours: 昨日睡眠时长
        days_until_exam: 距离考研天数
        recent_mood_stress: 最近情绪压力等级 (1-10)
    
    返回:
        压力分析结果
    """
    # 1. 计算各个压力源的得分
    stress_sources = []
    
    # DDL 压力（权重：40%）
    if ddl_score > 0:
        ddl_stress_level = ddl_score  # 直接使用 DDL 分数
        stress_sources.append({
            'source': 'ddl',
            'name': 'DDL任务压力',
            'score': ddl_stress_level,
            'weight': 0.4
        })
    
    # 睡眠不足压力（权重：25%）
    if sleep_hours is not None:
        # 理想睡眠 7-8 小时
        if sleep_hours < 6:
            sleep_stress_level = (6 - sleep_hours) / 6 * 100  # 睡眠越少，压力越大
        elif sleep_hours > 9:
            sleep_stress_level = (sleep_hours - 9) / 3 * 50  # 睡太多也有问题
        else:
            sleep_stress_level = 0
        
        stress_sources.append({
            'source': 'sleep',
            'name': '睡眠质量压力',
            'score': min(100, sleep_stress_level),
            'weight': 0.25
        })
    
    # 考研倒计时焦虑（权重：20%）
    if days_until_exam <= 365:  # 一年内
        if days_until_exam <= 30:
            exam_anxiety = 90  # 最后一个月，焦虑很高
        elif days_until_exam <= 90:
            exam_anxiety = 70  # 最后三个月，焦虑较高
        elif days_until_exam <= 180:
            exam_anxiety = 50  # 半年内，中等焦虑
        else:
            exam_anxiety = 30  # 半年以上，焦虑较低
        
        stress_sources.append({
            'source': 'exam',
            'name': '考研倒计时焦虑',
            'score': exam_anxiety,
            'weight': 0.2
        })
    
    # 心理压力（权重：15%）
    if recent_mood_stress is not None:
        # 情绪压力等级 1-10 转换为 0-100
        mood_stress_level = (recent_mood_stress - 1) / 9 * 100
        stress_sources.append({
            'source': 'mood',
            'name': '心理情绪压力',
            'score': mood_stress_level,
            'weight': 0.15
        })
    
    # 2. 计算加权总分
    if not stress_sources:
        return {
            'total_score': 0,
            'main_sources': [],
            'analysis': '暂无压力数据',
            'suggestions': []
        }
    
    # 按分数排序，选择最高的 1-2 个
    stress_sources.sort(key=lambda x: x['score'], reverse=True)
    
    # 选择主要压力源（分数 > 30 的，最多 2 个）
    main_sources = []
    for source in stress_sources[:2]:
        if source['score'] > 30:
            main_sources.append(source)
    
    # 如果没有明显压力源，选择分数最高的一个
    if not main_sources and stress_sources:
        main_sources = [stress_sources[0]]
    
    return {
        'total_score': sum(s['score'] * s['weight'] for s in stress_sources),
        'main_sources': main_sources,
        'all_sources': stress_sources
    }


def _default_persona(days_until_exam: int) -> str:
    # 9-12 月或考前 120 天内，更偏向情绪托底。
    current_month = datetime.now().month
    if current_month >= 9 or days_until_exam <= 120:
        return "高同理心的情感树洞"
    return "理性的学业规划师"


def _default_ddl_plan() -> str:
    return (
        "1. 今天：先完成最紧急DDL的最小可交付版本（30-60分钟起步）。\n"
        "2. 明天：补齐核心内容并进行一次自测/核对清单。\n"
        "3. 后天：留出30分钟做最终检查与提交，避免临近截止再冲刺。"
    )


def _build_algorithmic_ddl_plan(ddl_context: Optional[Dict[str, Any]]) -> str:
    if not ddl_context:
        return _default_ddl_plan()

    task_to_move = ddl_context.get("task_to_move") or {}
    next3_days = ddl_context.get("next3_days") or []
    light_days = ddl_context.get("light_days") or []
    target_date = ddl_context.get("recommended_target_date")

    def _mmdd(iso_or_date: Optional[str]) -> str:
        if not iso_or_date:
            return ""
        try:
            # iso: YYYY-MM-DD
            parts = iso_or_date.split("-")
            if len(parts) == 3:
                return f"{int(parts[1])}月{int(parts[2])}日"
        except Exception:
            pass
        return iso_or_date

    move_title = task_to_move.get("note_text") or "未命名DDL"
    from_date = task_to_move.get("from_date")

    def _day_brief(d: Dict[str, Any]) -> str:
        day_iso = d.get("date")
        day_str = _mmdd(day_iso)
        count = d.get("count", 0)
        tasks = d.get("tasks") or []
        if tasks and isinstance(tasks, list) and len(tasks) > 0:
            return f"{day_str}({count}个：{tasks[0]})"
        return f"{day_str}({count}个)"

    high_line = "、".join([_day_brief(d) for d in next3_days if d.get("date")])
    light_line = "、".join([_day_brief(d) for d in light_days if d.get("date")])

    # 下面输出严格“基于数据统计”的那几句
    plan = []
    plan.append(f"接下来 3 天（{high_line}）DDL集中度偏高。")
    if light_days:
        plan.append(f"相对更省心的是这些天（{light_line}）。")

    if target_date and from_date:
        plan.append(
            f"建议把“{move_title}”（原截止 {_mmdd(from_date)}）挪到 {_mmdd(target_date)}（任务更少、压力更可控的窗口）。"
        )

    # 三天执行建议（按数据：当天有什么未完成DDL就优先处理）
    if next3_days:
        plan.append("接下来三天执行顺序：")
        for i, day_obj in enumerate(next3_days):
            d = day_obj.get("date")
            tasks = day_obj.get("tasks") or []
            count = day_obj.get("count", 0)
            if tasks:
                plan.append(f"- {_mmdd(d)}：({count}个未完成DDL) 优先处理：{('、'.join(tasks[:2]) if tasks else '')}。")
            else:
                plan.append(f"- {_mmdd(d)}：({count}个未完成DDL) 先做最小推进，为后续的“搬入DDL”打地基。")

    # 补一句“落地规则”
    plan.append("落地规则：每次只承诺一个可完成的动作（例如写20分钟/做题15题/整理一节），做到就算赢。")

    return "\n".join(plan)


async def generate_dual_track_support_with_deepseek(
    stress_analysis: Dict[str, Any],
    days_until_exam: int,
    user_info: Optional[Dict[str, Any]] = None,
    ddl_context: Optional[Dict[str, Any]] = None
) -> Dict[str, str]:
    """
    生成双轨支持信息（仅文本建议，不做任何任务/DDL写回）。

    返回:
        {
            "persona": "...",
            "empathy_message": "...",
            "ddl_plan": "..."
        }
    """
    fallback_persona = _default_persona(days_until_exam)
    fallback_message = (
        "你现在的压力反应是正常的，不代表你做得不够好。"
        "先把注意力放回今天最关键的一件事，按小步推进，状态会逐步回稳。"
        "如果今天精力波动，也没关系，完成最小目标就算赢。"
    )
    fallback_plan = _build_algorithmic_ddl_plan(ddl_context)

    if not settings.DEEPSEEK_API_KEY:
        return {
            "persona": fallback_persona,
            "empathy_message": fallback_message,
            "ddl_plan": fallback_plan
        }

    main_sources = stress_analysis.get("main_sources", [])
    total_score = stress_analysis.get("total_score", 0)
    source_desc = "、".join([s.get("name", "未知压力源") for s in main_sources]) if main_sources else "暂无明显高压源"
    username = (user_info or {}).get("username", "同学")

    ddl_context_json = ddl_context or {}
    prompt = f"""你是考研支持系统中的“人格切换引擎 + 情绪安抚教练”。
请基于输入信息返回一个 JSON 对象（仅 JSON，不要代码块，不要额外解释）：

{{
  "persona": "理性的学业规划师 或 高同理心的情感树洞（二选一）",
  "empathy_message": "120-220字，温和、具体、非说教，能缓解焦虑并鼓励行动；内容要结合下面的DDL计划要点"
}}

输入信息（用于生成情绪安抚与行动鼓励；DDL计划由系统算法生成，不要求你在这里重写）：
- 用户：{username}
- 总体压力分：{total_score:.1f}/100
- 主要压力源：{source_desc}
- 距离考试天数：{days_until_exam}

补充DDL统计上下文（用于让 empathy 更具体；你只要“提到”这些统计，不要改动日期、不用重写 ddl_plan）：
{json.dumps(ddl_context_json, ensure_ascii=False)}

规则：
1) 当距离考试 <=120天 或当前处于9-12月时，persona优先“高同理心的情感树洞”；
2) 其他阶段优先“理性的学业规划师”；
3) 不要给医学诊断，不要夸张承诺；
4) empathy_message 不要说教，要明确“下一步怎么做”。
"""

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{settings.DEEPSEEK_BASE_URL}/v1/chat/completions",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {settings.DEEPSEEK_API_KEY}"
                },
                json={
                    "model": "deepseek-chat",
                    "messages": [
                        {
                            "role": "system",
                            "content": "你是严谨的JSON输出助手，必须只返回合法JSON。"
                        },
                        {
                            "role": "user",
                            "content": prompt
                        }
                    ],
                    "temperature": 0.5,
                    "max_tokens": 500,
                    "stream": False
                }
            )
            if response.status_code != 200:
                return {
                    "persona": fallback_persona,
                    "empathy_message": fallback_message,
                    "ddl_plan": fallback_plan
                }

            result = response.json()
            raw = result["choices"][0]["message"]["content"].strip()
            parsed = json.loads(raw)
            persona = parsed.get("persona") or fallback_persona
            empathy_message = parsed.get("empathy_message") or fallback_message
            ddl_plan = fallback_plan
            return {
                "persona": persona,
                "empathy_message": empathy_message,
                "ddl_plan": ddl_plan
            }
    except Exception as e:
        print(f"Dual-track support 生成失败: {e}")
        return {
            "persona": fallback_persona,
            "empathy_message": fallback_message,
            "ddl_plan": fallback_plan
        }


async def generate_stress_prescription_with_deepseek(
    stress_analysis: Dict,
    user_info: Optional[Dict] = None
) -> str:
    """
    使用 DeepSeek 生成压力处方
    
    参数:
        stress_analysis: 压力分析结果
        user_info: 用户信息（可选）
    
    返回:
        AI 生成的压力处方建议（流式）
    """
    if not settings.DEEPSEEK_API_KEY:
        return "DeepSeek API key 未配置，无法生成压力处方。"
    
    # 构建 prompt
    main_sources = stress_analysis.get('main_sources', [])
    total_score = stress_analysis.get('total_score', 0)
    
    if not main_sources:
        prompt = "用户目前压力较小，状态良好。请给出鼓励和保持建议。"
    else:
        source_desc = "、".join([s['name'] for s in main_sources])
        source_details = "\n".join([
            f"- {s['name']}: {s['score']:.1f}分"
            for s in main_sources
        ])
        
        prompt = f"""你是一位专业的考研心理辅导师。请根据以下压力分析数据，为学生生成一份简洁实用的压力处方。

【压力分析】
总体压力指数: {total_score:.1f}/100
主要压力来源: {source_desc}

详细数据:
{source_details}

【要求】
1. 简洁明了，控制在 200-300 字
2. 针对主要压力源给出具体可行的建议
3. 包含以下部分：
   - 压力诊断（1-2句话）
   - 具体建议（2-3条，带序号）
   - 鼓励的话（1句）
4. 语气温和、专业、鼓励
5. 避免说教，注重实用性

请生成压力处方："""
    
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{settings.DEEPSEEK_BASE_URL}/v1/chat/completions",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {settings.DEEPSEEK_API_KEY}"
                },
                json={
                    "model": "deepseek-chat",
                    "messages": [
                        {
                            "role": "system",
                            "content": "你是一位专业、温和的考研心理辅导师，擅长分析学生压力并提供实用建议。"
                        },
                        {
                            "role": "user",
                            "content": prompt
                        }
                    ],
                    "temperature": 0.7,
                    "max_tokens": 500,
                    "stream": False
                }
            )
            
            if response.status_code == 200:
                result = response.json()
                return result['choices'][0]['message']['content']
            else:
                return f"DeepSeek API 调用失败: {response.status_code}"
                
    except Exception as e:
        print(f"DeepSeek API 错误: {e}")
        return f"生成压力处方失败: {str(e)}"


async def generate_stress_prescription_stream(
    stress_analysis: Dict,
    user_info: Optional[Dict] = None
):
    """
    使用 DeepSeek 生成压力处方（流式输出）
    
    参数:
        stress_analysis: 压力分析结果
        user_info: 用户信息（可选）
    
    Yields:
        AI 生成的文本片段
    """
    if not settings.DEEPSEEK_API_KEY:
        yield "DeepSeek API key 未配置，无法生成压力处方。"
        return
    
    # 构建 prompt
    main_sources = stress_analysis.get('main_sources', [])
    total_score = stress_analysis.get('total_score', 0)
    
    if not main_sources:
        prompt = "用户目前压力较小，状态良好。请给出鼓励和保持建议。"
    else:
        source_desc = "、".join([s['name'] for s in main_sources])
        source_details = "\n".join([
            f"- {s['name']}: {s['score']:.1f}分"
            for s in main_sources
        ])
        
        prompt = f"""你是一位专业的考研心理辅导师。请根据以下压力分析数据，为学生生成一份简洁实用的压力处方。

【压力分析】
总体压力指数: {total_score:.1f}/100
主要压力来源: {source_desc}

详细数据:
{source_details}

【要求】
1. 简洁明了，控制在 200-300 字
2. 针对主要压力源给出具体可行的建议
3. 包含以下部分：
   - 压力诊断（1-2句话）
   - 具体建议（2-3条，带序号）
   - 鼓励的话（1句）
4. 语气温和、专业、鼓励
5. 避免说教，注重实用性

请生成压力处方："""
    
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            async with client.stream(
                "POST",
                f"{settings.DEEPSEEK_BASE_URL}/v1/chat/completions",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {settings.DEEPSEEK_API_KEY}"
                },
                json={
                    "model": "deepseek-chat",
                    "messages": [
                        {
                            "role": "system",
                            "content": "你是一位专业、温和的考研心理辅导师，擅长分析学生压力并提供实用建议。"
                        },
                        {
                            "role": "user",
                            "content": prompt
                        }
                    ],
                    "temperature": 0.7,
                    "max_tokens": 500,
                    "stream": True
                }
            ) as response:
                if response.status_code != 200:
                    yield f"DeepSeek API 调用失败: {response.status_code}"
                    return
                
                import json
                async for line in response.aiter_lines():
                    if line.startswith("data: "):
                        data_str = line[6:]  # 移除 "data: " 前缀
                        if data_str.strip() == "[DONE]":
                            break
                        try:
                            data = json.loads(data_str)
                            if 'choices' in data and len(data['choices']) > 0:
                                delta = data['choices'][0].get('delta', {})
                                content = delta.get('content', '')
                                if content:
                                    yield content
                        except json.JSONDecodeError:
                            continue
                            
    except Exception as e:
        print(f"DeepSeek API 流式错误: {e}")
        yield f"\n\n生成压力处方时出错: {str(e)}"
