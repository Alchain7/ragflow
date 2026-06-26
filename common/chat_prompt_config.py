from copy import deepcopy


GENERAL_CHAT_SYSTEM_PROMPT = (
    "You are a helpful AI assistant. Answer the user's question directly and "
    "clearly. Use the conversation history when it is relevant."
)

KNOWLEDGE_PARAMETER_KEY = "knowledge"
KNOWLEDGE_PARAMETER = {"key": KNOWLEDGE_PARAMETER_KEY, "optional": False}
KNOWLEDGE_EMPTY_ANSWER_MARKERS = (
    "知识库中未找到您要的答案",
    "在知识库中未找到您要寻找的答案",
    "The answer you are looking for is not found in the knowledge base",
    "The answer you are looking for is not found in the dataset",
    "No relevant content was found in the knowledge base",
)


def _has_knowledge_placeholder(prompt_config: dict) -> bool:
    return "{knowledge}" in (prompt_config or {}).get("system", "")


def _has_knowledge_parameter(prompt_config: dict) -> bool:
    return any(
        isinstance(parameter, dict) and parameter.get("key") == KNOWLEDGE_PARAMETER_KEY
        for parameter in (prompt_config or {}).get("parameters", []) or []
    )


def _without_knowledge_parameter(parameters: list) -> list:
    return [
        parameter
        for parameter in parameters or []
        if not (isinstance(parameter, dict) and parameter.get("key") == KNOWLEDGE_PARAMETER_KEY)
    ]


def _ensure_knowledge_parameter(parameters: list) -> list:
    next_parameters = _without_knowledge_parameter(parameters)
    next_parameters.append(deepcopy(KNOWLEDGE_PARAMETER))
    return next_parameters


def normalize_prompt_config_for_kb_mode(
    prompt_config: dict | None,
    has_knowledge: bool,
    rag_system_prompt: str | None = None,
) -> dict:
    """Keep chat prompt config aligned with general-chat vs RAG mode."""
    next_config = deepcopy(prompt_config or {})
    next_config.setdefault("parameters", [])
    next_config.setdefault("system", "")

    if not has_knowledge:
        stale_knowledge_prompt = _has_knowledge_placeholder(next_config) or _has_knowledge_parameter(next_config)
        next_config["parameters"] = _without_knowledge_parameter(next_config.get("parameters", []))
        next_config["empty_response"] = ""
        next_config["quote"] = False
        next_config["use_kg"] = False
        next_config["toc_enhance"] = False
        if stale_knowledge_prompt or not next_config.get("system", "").strip():
            next_config["system"] = GENERAL_CHAT_SYSTEM_PROMPT
        return next_config

    if rag_system_prompt and "{knowledge}" not in next_config.get("system", ""):
        next_config["system"] = rag_system_prompt
    next_config["parameters"] = _ensure_knowledge_parameter(next_config.get("parameters", []))
    next_config["quote"] = True
    return next_config


def sanitize_general_chat_history(messages: list[dict]) -> list[dict]:
    """Remove stale RAG empty-answer assistant turns when chat has no KB."""
    sanitized = []
    for message in messages:
        if message.get("role") == "assistant":
            content = message.get("content", "")
            if any(marker in content for marker in KNOWLEDGE_EMPTY_ANSWER_MARKERS):
                continue
        sanitized.append(message)
    return sanitized
