import json
import logging
from typing import Any, Callable, Optional, Type, TypeVar
from pydantic import BaseModel, ValidationError
from modules.ai_agent_orchestration.src.adapters.llm_adapter import LLMAdapter
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# Safety hooks, registered by the host application (the backend registers the
# guardrails at startup). Kept as plain callables so this module, and its
# tests, never depend on the guardrails package.
#   input redactor: prompt text -> the same text with personal information replaced
#   output guard:   generated text -> None if safe to show a learner, else a reason
_input_redactor: Optional[Callable[[str], str]] = None
_output_guard: Optional[Callable[[str], Optional[str]]] = None


def set_safety_hooks(input_redactor: Optional[Callable[[str], str]] = None,
                     output_guard: Optional[Callable[[str], Optional[str]]] = None) -> None:
    global _input_redactor, _output_guard
    _input_redactor, _output_guard = input_redactor, output_guard


def _text_leaves(value: Any) -> list:
    """Every string inside a parsed model, i.e. everything a learner could see."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _text_leaves(v)]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _text_leaves(v)]
    return []


class UnsafeOutput(ValueError):
    """Generated content failed the output guard even after a safe-regeneration retry."""

class BaseAgent:
    """Base utility for all AI agents providing robust JSON-mode LLM calling."""
    
    def __init__(self, llm_adapter: LLMAdapter):
        self.llm = llm_adapter
        self.prompts_dir = Path(__file__).parent.parent / "prompts"

    def load_prompt(self, filename: str) -> str:
        """Load a system prompt template from the prompts directory."""
        return _read_prompt(str(self.prompts_dir / filename))

    @staticmethod
    def to_prompt_json(data) -> str:
        """Compact JSON for prompts: no indentation, and raw UTF-8 so Hindi text isn't
        inflated into \\uXXXX escapes (both cut input tokens substantially)."""
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)

    def call_llm_json(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Type[T],
        max_retries: int = 1
    ) -> T:
        """Call the LLM and enforce structured JSON output matching the Pydantic model.

        With safety hooks registered: personal information is redacted from the
        prompt before it leaves the server, and the parsed output is checked
        before it is returned. Unsafe output is regenerated once with an explicit
        safety instruction; if it is still unsafe, the built-in offline teacher
        writes the content instead, so the lesson continues without it.
        """
        if _input_redactor is not None:
            try:
                user_prompt = _input_redactor(user_prompt)
            except Exception:
                logger.exception("Input redaction failed; sending prompt unredacted")
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ]
        unsafe_retry_used = False
        
        last_error = None
        # One extra pass is reserved for a safe regeneration; JSON repairs stop at max_retries.
        for attempt in range(max_retries + 2):
            if attempt > max_retries and not unsafe_retry_used:
                break
            try:
                response_text = self.llm.complete(messages)
                
                # Extract JSON if wrapped in markdown
                if "```json" in response_text:
                    json_str = response_text.split("```json")[1].split("```")[0].strip()
                elif "```" in response_text:
                    json_str = response_text.split("```")[1].split("```")[0].strip()
                else:
                    json_str = response_text.strip()
                    
                data = json.loads(json_str)
                parsed = response_model.model_validate(data)
                problem = self._output_problem(parsed)
                if problem is None:
                    return parsed
                if not unsafe_retry_used:
                    unsafe_retry_used = True
                    logger.warning("Output guard rejected %s (%s); regenerating safely", response_model.__name__, problem)
                    messages.append({"role": "assistant", "content": response_text})
                    messages.append({"role": "user", "content": (
                        "That response is not appropriate for a school learner and cannot be shown. "
                        "Rewrite it to teach the same learning goal safely and age-appropriately, with no harmful, "
                        "explicit, abusive or operational-harm content, in the same JSON schema.")})
                    continue
                return self._safe_fallback(messages, response_model, problem)
                
            except (json.JSONDecodeError, ValidationError) as e:
                last_error = e
                logger.warning(f"LLM JSON extraction failed on attempt {attempt}: {e}")
                
                # Repair prompt sequence
                if attempt < max_retries:
                    messages.append({"role": "assistant", "content": response_text})
                    messages.append({
                        "role": "user",
                        "content": f"Your previous response failed validation. Error: {str(e)[:500]}. Please provide a valid JSON matching the exact schema requested, with no extra text or markdown wrappers."
                    })
                else:
                    break
                    
        raise ValueError(f"Failed to get valid JSON from LLM after {max_retries} retries. Last error: {last_error}")

    @staticmethod
    def _output_problem(parsed: BaseModel) -> Optional[str]:
        if _output_guard is None:
            return None
        try:
            return _output_guard("\n".join(_text_leaves(parsed.model_dump())))
        except Exception:
            logger.exception("Output guard failed; allowing output")
            return None

    def _safe_fallback(self, messages, response_model: Type[T], problem: str) -> T:
        from modules.ai_agent_orchestration.src.adapters.offline_teacher import offline_reply

        logger.error("Output guard rejected %s twice (%s); using the offline teacher", response_model.__name__, problem)
        try:
            return response_model.model_validate(json.loads(offline_reply(messages[:2])))
        except Exception as e:
            raise UnsafeOutput(f"Generated content failed the safety check: {problem}") from e


@lru_cache(maxsize=None)
def _read_prompt(path: str) -> str:
    prompt_path = Path(path)
    if not prompt_path.exists():
        raise FileNotFoundError(f"Prompt file not found: {prompt_path}")
    return prompt_path.read_text(encoding="utf-8")
