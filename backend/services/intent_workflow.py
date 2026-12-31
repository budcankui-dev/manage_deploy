"""意图工作流入口。

支持 LLM（Qwen via DashScope）和规则解析器两种引擎，通过配置切换。
LLM 失败时自动 fallback 到规则解析器。
"""

from __future__ import annotations

import logging
from typing import Any

from config import settings
from services.intent_parser import ParseResult, parse_intent, validate_draft_fields
from services.system_settings import (
    allow_rule_intent_fallback,
    modality_for_task_from_settings,
    should_use_llm_intent_parser,
)

logger = logging.getLogger(__name__)

USER_VIDEO_DEMO_PROFILE = {
    "profile_id": "video_industrial_inspection_720p",
    "source": "synthetic",
    "frame_count": 100,
    "resolution": "720p",
    "fps": 30,
    "frame_stride": 30,
    "warmup_frames": 10,
    "measured_frames": 30,
    "video_asset": "bottle-detection.mp4",
    "inference_mode": "yolo_onnx",
    "model_name": "yolov5n",
    "model_path": "models/yolov5n-fp32.onnx",
    "class_names_path": "models/coco.names",
}

USER_VIDEO_PROFILE_ERROR_FIELDS = (
    "视频片段帧范围",
    "参与统计帧数",
    "视频分辨率",
    "帧率",
    "fps",
)


def _apply_runtime_result_overrides(
    result: ParseResult,
    runtime_settings: dict[str, Any] | None,
) -> ParseResult:
    result.modality = modality_for_task_from_settings(
        result.task_type,
        result.modality,
        runtime_settings,
    )
    return result


def _apply_user_video_demo_profile(result: ParseResult) -> ParseResult:
    if result.task_type != "low_latency_video_pipeline":
        return result

    result.data_profile = {**(result.data_profile or {}), **USER_VIDEO_DEMO_PROFILE}
    parser_errors = [
        error
        for error in result.validation_errors
        if not any(field in error for field in USER_VIDEO_PROFILE_ERROR_FIELDS)
    ]
    validation_errors = validate_draft_fields(
        {
            "task_type": result.task_type,
            "source_name": result.source_name,
            "destination_name": result.destination_name,
            "business_start_time": result.business_start_time,
            "business_end_time": result.business_end_time,
            "data_profile": result.data_profile,
            "runtime_plan": result.runtime_plan,
        }
    )
    result.validation_errors = list(dict.fromkeys([*parser_errors, *validation_errors]))
    result.parse_status = "incomplete" if result.validation_errors else "valid"
    if result.validation_errors:
        result.assistant_message = "已识别视频AI推理任务，请补充：" + "；".join(result.validation_errors)
    else:
        result.assistant_message = (
            f"已解析视频AI推理任务，从 {result.source_name} 到 {result.destination_name}。"
            "视频采用系统预置演示参数，包含固定测试视频和 30 帧 P90 统计；请确认提交。"
        )
    return result


async def run_intent_workflow(
    utterance: str,
    existing_draft: dict[str, Any] | None = None,
    valid_nodes: list[str] | None = None,
    runtime_settings: dict[str, Any] | None = None,
    apply_user_demo_defaults: bool = False,
) -> tuple[ParseResult, dict[str, Any]]:
    configured_runtime = runtime_settings or {
        "intent_parser_mode": settings.intent_parser_engine,
        "intent_rule_fallback_enabled": True,
    }

    if should_use_llm_intent_parser(configured_runtime):
        try:
            from services.llm_intent_parser import parse_intent_llm

            result, raw_response = await parse_intent_llm(utterance, existing_draft, valid_nodes)
            trace = {
                "engine": "llm_qwen",
                "model": settings.dashscope_model,
                "parser_name": result.parser_name,
                "parser_version": result.parser_version,
                "raw_llm_response": raw_response,
            }
            if apply_user_demo_defaults:
                result = _apply_user_video_demo_profile(result)
            return _apply_runtime_result_overrides(result, configured_runtime), trace
        except Exception as exc:
            if not allow_rule_intent_fallback(configured_runtime):
                raise
            logger.warning(f"LLM intent parse failed, falling back to rule parser: {exc}")

    result = parse_intent(utterance, existing_draft, valid_nodes)
    if apply_user_demo_defaults:
        result = _apply_user_video_demo_profile(result)
    trace = {
        "engine": "rule_parser",
        "parser_name": result.parser_name,
        "parser_version": result.parser_version,
        "steps": [
            "merge_existing_draft",
            "extract_source_destination",
            "extract_time",
            "parse_task_type",
            "extract_business_objective",
            "validate_constraints",
            "check_required_fields",
        ],
    }
    return _apply_runtime_result_overrides(result, configured_runtime), trace
