"""
LLM客户端封装
统一使用OpenAI格式调用

Dual-auth support
-----------------
LLMClient now accepts credentials from two modes:

  Mode A — API Key (env vars LLM_API_KEY / LLM_BASE_URL / LLM_MODEL_NAME):
      LLMClient()  or  LLMClient(api_key="sk-...", base_url="...", model="...")

  Mode B — OAuth token (user-scoped, stored in CredentialStore):
      Use CredentialStore.resolve(credential_id=...) to get a ResolvedCredential,
      then pass it to LLMClient.from_resolved():
          resolved = CredentialStore.resolve(credential_id="user_abc")
          client   = LLMClient.from_resolved(resolved)

Background / unattended jobs should always use Mode A (API key from env vars).
Interactive / user-scoped calls may use Mode B when an OAuth token is available.
"""

import json
import re
from typing import Optional, Dict, Any, List
from openai import OpenAI

from ..config import Config


class LLMClient:
    """LLM客户端 — supports both API-key mode and OAuth token mode."""

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        *,
        auth_mode: str = "api_key",
        credential_id: Optional[str] = None,
    ):
        """
        Create an LLMClient in API-key mode (default).

        Parameters
        ----------
        api_key:
            The API key (or OAuth access token in oauth mode).
            Falls back to Config.LLM_API_KEY if not provided.
        base_url:
            LLM base URL.  Falls back to Config.LLM_BASE_URL.
        model:
            Model name.  Falls back to Config.LLM_MODEL_NAME.
        auth_mode:
            "api_key" (default) or "oauth".  Stored for introspection only;
            does not affect the actual HTTP call (both send a Bearer token).
        credential_id:
            Credential ID used when auth_mode="oauth", stored for audit logging.
        """
        self.api_key = api_key or Config.LLM_API_KEY
        self.base_url = base_url or Config.LLM_BASE_URL
        self.model = model or Config.LLM_MODEL_NAME
        self.auth_mode = auth_mode
        self.credential_id = credential_id

        if not self.api_key:
            raise ValueError("LLM_API_KEY 未配置")

        self.client = OpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
        )

    @classmethod
    def from_resolved(cls, resolved: Any) -> "LLMClient":
        """
        Create an LLMClient from a ResolvedCredential (returned by
        CredentialStore.resolve()).

        This is the preferred way to create an auth-aware client when the
        caller holds a ResolvedCredential object.

        Example
        -------
            from app.services.llm_credential_store import CredentialStore
            resolved = CredentialStore.resolve(credential_id="user_abc")
            client   = LLMClient.from_resolved(resolved)
        """
        return cls(
            api_key=resolved.api_key,
            base_url=resolved.base_url,
            model=resolved.model,
            auth_mode=resolved.mode,
            credential_id=resolved.credential_id,
        )
    
    def chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int = 4096,
        response_format: Optional[Dict] = None
    ) -> str:
        """
        发送聊天请求
        
        Args:
            messages: 消息列表
            temperature: 温度参数
            max_tokens: 最大token数
            response_format: 响应格式（如JSON模式）
            
        Returns:
            模型响应文本
        """
        kwargs = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        
        if response_format:
            kwargs["response_format"] = response_format
        
        response = self.client.chat.completions.create(**kwargs)
        content = response.choices[0].message.content
        # 部分模型（如MiniMax M2.5）会在content中包含<think>思考内容，需要移除
        content = re.sub(r'<think>[\s\S]*?</think>', '', content).strip()
        return content
    
    def chat_json(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
        max_tokens: int = 4096
    ) -> Dict[str, Any]:
        """
        发送聊天请求并返回JSON
        
        Args:
            messages: 消息列表
            temperature: 温度参数
            max_tokens: 最大token数
            
        Returns:
            解析后的JSON对象
        """
        response = self.chat(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format={"type": "json_object"}
        )
        # 清理markdown代码块标记
        cleaned_response = response.strip()
        cleaned_response = re.sub(r'^```(?:json)?\s*\n?', '', cleaned_response, flags=re.IGNORECASE)
        cleaned_response = re.sub(r'\n?```\s*$', '', cleaned_response)
        cleaned_response = cleaned_response.strip()

        try:
            return json.loads(cleaned_response)
        except json.JSONDecodeError:
            raise ValueError(f"LLM返回的JSON格式无效: {cleaned_response}")

