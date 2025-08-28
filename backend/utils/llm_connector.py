import requests
import json
import os
import openai
import asyncio
from typing import Optional, List, Dict, Any, Union
from dotenv import load_dotenv

load_dotenv()

class LLMConnector:
    def __init__(self, api_key: str = "", llm_provider: str = "gemini"):
        self.llm_provider = llm_provider.lower()
        if self.llm_provider == "gemini":
            self.api_key = api_key or os.getenv("GEMINI_API_KEY", "")
            self.base_url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent"
            if not self.api_key:
                raise ValueError("GEMINI_API_KEY environment variable not set.")
            # Validate API key
            try:
                response = requests.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={self.api_key}", timeout=10)
                response.raise_for_status()
            except requests.exceptions.RequestError as e: # Corrected from RequestException to RequestError
                raise ValueError(f"Invalid or unauthorized Gemini API key: {e}")
        elif self.llm_provider == "openai":
            self.api_key = api_key or os.getenv("OPENAI_API_KEY", "")
            openai.api_key = self.api_key
            self.client = openai.OpenAI(api_key=self.api_key)
            if not self.api_key:
                raise ValueError("OPENAI_API_KEY environment variable not set.")
        else:
            raise ValueError("Unsupported LLM provider. Choose 'gemini' or 'openai'.")

    async def call_llm_api(
        self,
        # Removed 'prompt' argument. All input should now be via 'messages'.
        messages: List[Dict[str, Any]], # Made messages a required argument and removed Optional
        response_schema: Optional[dict] = None,
        model: Optional[str] = None,
    ) -> Union[str, dict, None]:
        """
        Asynchronously calls the configured LLM (OpenAI or Gemini).
        Expects a 'messages' list containing the conversation history and current query.
        """
        llm_messages: List[Dict[str, Any]] = messages # Directly use the provided messages

        # Validate message structure
        def _validate_messages(msgs: List[Dict[str, Any]]) -> bool:
            if not msgs: # Check if the overall messages list is empty
                return False
            for msg in msgs:
                # Check for basic structure of a message dictionary
                if not isinstance(msg, dict) or "role" not in msg or "parts" not in msg:
                    return False
                
                # Check if role is valid
                # Ensure the 'function' and 'tool' roles are handled if you use them.
                if msg["role"] not in ["user", "model", "assistant", "function", "tool"]: # Added 'assistant' for OpenAI compatibility
                    return False
                
                # Check if 'parts' is a non-empty list
                if not isinstance(msg["parts"], list) or not msg["parts"]:
                    return False
                
                # Check each part within the 'parts' list
                for part in msg["parts"]:
                    # Ensure each part is a dictionary and has a non-empty 'text'
                    if not isinstance(part, dict) or "text" not in part or not isinstance(part["text"], str) or not part["text"].strip():
                        return False
            return True

        # Initial validation of the messages list
        if not llm_messages or not _validate_messages(llm_messages):
            print("❌ Error: Invalid or empty message structure provided to call_llm_api.")
            return None

        # Gemini-specific cleanup for consecutive user roles
        # The 'prompt' related logic has been removed as 'messages' is now the sole input method.
        # Also, removed truncation to ensure full history is sent after cleaning.
        if self.llm_provider == "gemini":
            cleaned_messages = []
            prev_role = None
            for msg in llm_messages:
                # Skip consecutive user messages (Gemini API limitation)
                # This also effectively handles 'assistant' role if it was converted from 'model' for OpenAI
                current_role = "user" if msg["role"] == "user" else "model" # Canonical role for Gemini
                if current_role == prev_role and current_role == "user":
                    continue
                
                # Ensure parts are always in expected format for Gemini (list of dicts with 'text' or 'inlineData')
                gemini_parts = []
                for part in msg.get("parts", []):
                    if "text" in part:
                        gemini_parts.append({"text": part["text"]})
                    # Add handling for other part types like 'inlineData' if needed in the future
                
                if gemini_parts: # Only add message if it has valid parts
                    cleaned_messages.append({"role": current_role, "parts": gemini_parts})
                    prev_role = current_role
            
            llm_messages = cleaned_messages # Use the full cleaned history

            # Final check after cleanup
            if not llm_messages:
                print("❌ Error: No valid messages after Gemini cleanup.")
                return None

        # Sanitize payload (remains largely the same)
        def _sanitize_payload(payload: dict) -> dict:
            sanitized = payload.copy()
            for content in sanitized.get("contents", []):
                for part in content.get("parts", []):
                    if "text" in part and part["text"] is not None:
                        # Replace Indian Rupee symbol and encode/decode to remove non-ascii characters
                        part["text"] = str(part["text"]).replace("₹", "INR ").encode('ascii', 'ignore').decode('ascii')
                        # Truncate to avoid token limits, ensures individual parts are not too large
                        if len(part["text"]) > 4000:
                            part["text"] = part["text"][:4000]
            return sanitized

        # Construct payload
        # This part now consistently uses the processed llm_messages
        payload = {"contents": llm_messages} 
        if response_schema:
            # For Gemini, structured responses use responseMimeType and responseSchema
            payload["generationConfig"] = {
                "responseMimeType": "application/json",
                "responseSchema": response_schema,
                "temperature": 0.7,
                "maxOutputTokens": 1024
            }
            # If using tool calling with schema, the structure might be different (e.g., tools and tool_config)
            # This current schema usage is for direct JSON output from LLM.
        else:
            payload["generationConfig"] = {"temperature": 0.7, "maxOutputTokens": 1024}
        
        payload = _sanitize_payload(payload)

        # Debug payload (These prints are helpful for debugging, remove in production)
        print("\n--- LLM API Request Payload (before sending) ---")
        print(json.dumps(payload, indent=2))
        print("--- END LLM API Request Payload ---\n")

        # Gemini handling
        if self.llm_provider == "gemini":
            headers = {"Content-Type": "application/json"}
            api_url = f"{self.base_url}?key={self.api_key}"
            max_retries = 3
            retry_delay = 5
            for attempt in range(max_retries):
                try:
                    response = await asyncio.to_thread(
                        requests.post, api_url, headers=headers, data=json.dumps(payload), timeout=30
                    )
                    response.raise_for_status() # Raise HTTPError for bad responses (4xx or 5xx)
                    result = response.json()
                    
                    print("\n--- LLM API Response (Raw) ---")
                    print(json.dumps(result, indent=2))
                    print("--- END LLM API Response (Raw) ---\n")
                    
                    candidates = result.get("candidates", [])
                    if candidates and candidates[0].get("content"):
                        parts = candidates[0]["content"].get("parts", [])
                        if parts and parts[0].get("text"):
                            text_response = parts[0]["text"]
                            if response_schema:
                                try:
                                    # If a response schema was provided, try to parse the response as JSON
                                    return json.loads(text_response)
                                except json.JSONDecodeError:
                                    # If JSON parsing fails, log a warning and return the raw text
                                    print(f"⚠️ Malformed JSON response from LLM for schema: {text_response}")
                                    return text_response
                            return text_response # Return raw text if no schema was expected
                    
                    # Handle cases where LLM response might be blocked
                    if result.get("promptFeedback") and result["promptFeedback"].get("blockReason"):
                        block_reason = result["promptFeedback"]["blockReason"]
                        print(f"❌ Gemini API Request Blocked. Reason: {block_reason}")
                        return f"Request blocked: {block_reason}"
                    
                    # Log if the response structure is unexpected (e.g., no candidates/content)
                    print(f"⚠️ Unexpected Gemini response structure or empty content: {result}")
                    return None

                except requests.exceptions.HTTPError as e:
                    # Catch HTTP errors specifically
                    error_msg = f"Gemini API HTTP error: {e.response.status_code}"
                    try:
                        error_details = e.response.json()
                        error_msg += f" - Details: {json.dumps(error_details, indent=2)}"
                    except json.JSONDecodeError:
                        error_msg += f" - Response: {e.response.text}"
                    
                    if e.response.status_code == 429: # Rate limit handling
                        print(f"Rate limit hit. Retrying in {retry_delay}s...")
                        await asyncio.sleep(retry_delay)
                        retry_delay *= 2
                        continue # Retry the request
                    
                    print(f"❌ {error_msg}")
                    return error_msg # Return the detailed HTTP error message

                except requests.exceptions.RequestException as e:
                    # Catch other request-related errors (e.g., network issues)
                    print(f"❌ Gemini API connection error: {e}")
                    return None
            
            # If all retries fail
            return "❌ Error: Failed to get a response from Gemini API after multiple retries."

        # OpenAI handling (consider implementing if you switch providers)
        elif self.llm_provider == "openai":
            try:
                # OpenAI chat completions API expects messages in a specific format
                # Ensure the 'messages' here align with OpenAI's expected roles ('user', 'assistant', 'system', 'tool')
                openai_messages = []
                for msg in llm_messages:
                    # Convert 'model' role to 'assistant' for OpenAI compatibility
                    role = "assistant" if msg["role"] == "model" else msg["role"]
                    # OpenAI typically expects 'content' key instead of 'parts'
                    if msg.get("parts") and msg["parts"][0].get("text"):
                        openai_messages.append({"role": role, "content": msg["parts"][0]["text"]})
                    # Add handling for other part types (e.g., images) if needed for OpenAI

                if not openai_messages:
                    print("❌ Error: No valid messages for OpenAI API call after conversion.")
                    return None

                response = self.client.chat.completions.create(
                    model=model or "gpt-3.5-turbo", # Use your preferred OpenAI model
                    messages=openai_messages,
                    # For structured JSON output with OpenAI, use response_format if model supports it
                    response_format={"type": "json_object"} if response_schema else None,
                    temperature=0.7,
                    max_tokens=1024
                )
                text_response = response.choices[0].message.content
                if response_schema:
                    try:
                        return json.loads(text_response)
                    except json.JSONDecodeError:
                        print(f"⚠️ Malformed JSON response from OpenAI: {text_response}")
                        return text_response
                return text_response
            except Exception as e:
                print(f"❌ OpenAI API error: {e}")
                return None
        
        return None # Fallback if provider is not handled