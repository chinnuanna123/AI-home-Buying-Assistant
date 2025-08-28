# home_buying_agent.py
import re
import json
from typing import Optional, List, Dict, Any
from modules.negotiation import NegotiationAssistant
from modules.legal_guidance import LegalGuide
from modules.mortgage_recommendation import MortgageRecommender
from modules.neighborhood_insights import NeighborhoodAnalyzer
from modules.marketing_description import MarketingContentGenerator
from modules.selected_properties_manager import get_selection_summary, load_selected_properties, clear_selected_properties
from utils.llm_connector import LLMConnector # Ensure LLMConnector is imported

def normalize_price(price_str: str) -> float:
    if not price_str:
        return 0.0

    price_str = price_str.lower().replace("₹", "").replace(",", "").strip()

    # Extract numeric value and unit using regex
    match = re.match(r"(\d+\.?\d*)\s*(cr|crore|lakh|lakhs)?", price_str)
    if not match:
        print(f"[WARNING] Could not parse price: {price_str}")
        return 0.0

    value, unit = match.groups()
    value = float(value)

    if unit in ["cr", "crore"]:
        return value * 1_00_00_000
    elif unit in ["lakh", "lakhs"]:
        return value * 1_00_000
    else:
        return value   # No unit → treat as raw rupees


class HomeBuyingAgent:
    def __init__(self, llm_connector: LLMConnector):
        self.llm_connector = llm_connector
        self.negotiation_assistant = NegotiationAssistant(llm_connector)
        self.legal_guide = LegalGuide(llm_connector)
        self.mortgage_recommender = MortgageRecommender(llm_connector)
        self.neighborhood_analyzer = NeighborhoodAnalyzer(llm_connector)
        self.marketing_generator = MarketingContentGenerator(llm_connector)

        self.property_searcher = None   # Will be injected externally
        self.selected_property = None # Holds the last property clicked or mentioned in a focused context

        self.user_chat_history = {} # In-memory chat history for each user
        self.last_ambiguous_query = {} # Stores the last query that resulted in an ambiguous location

    async def _determine_intent(self, query: str, chat_history: Optional[List[Dict[str, Any]]] = None, user_id: str = None) -> str:
        """
        Enhanced intent detection with memory context, forcing structured output using LLM.
        """
        print(f"[DEBUG] _determine_intent received query: '{query}'")
        print(f"[DEBUG] _determine_intent received chat_history: {chat_history}")

        # Get user's selection context for better intent detection
        selection_context = ""
        if user_id:
            try:
                summary = get_selection_summary(user_id)
                if summary["total_selected"] > 0:
                    selection_context = f"""
User Context: This user has previously selected {summary['total_selected']} properties.
Preferred Locations: {', '.join(summary['preferred_locations'][:3])}.
Recent interest pattern: {summary['selection_pattern']}
                    """
            except Exception as e:
                print(f"[ERROR] Warning: Could not load user context in intent detection: {e}")
        
        # Prepare messages in LLMConnector's expected format: [{"role": ..., "parts": [{"text": ...}]}]
        messages_for_llm = []
        if chat_history:
            for i, msg in enumerate(chat_history):
                # Ensure the message from frontend has 'role' and 'text' and 'text' is not empty
                if "role" in msg and "text" in msg and msg["text"] is not None and msg["text"].strip() != "":
                    role = "user" if msg["role"].lower() == "user" else "model" # Standardize role for LLM
                    messages_for_llm.append({"role": role, "parts": [{"text": msg["text"]}]})
                    print(f"[DEBUG] _determine_intent converting chat_history[{i}]: role={msg['role']}, text='{msg['text'][:50]}...' -> valid")
                else:
                    print(f"[WARNING] _determine_intent skipping invalid chat_history[{i}]: {msg}")

        # Append the current query as the latest user message
        prompt_text = f"""
{selection_context}
 
Analyze the following user query and identify the primary intent based on the provided list of keywords.
Consider the user's previous property selections and recent chat context when determining the most relevant intent.

Available Intents (respond ONLY with one of these keywords):
- SEARCH_PROPERTY
- NEGOTIATE
- LEGAL_GUIDANCE
- MORTGAGE_RECOMMENDATION
- NEIGHBORHOOD_INSIGHTS
- MARKETING_DESCRIPTION
- COMPARE_SELECTED (user wants to compare properties they have selected)
- SELECTION_INSIGHTS (user asks about their selections, patterns, or general advice on their selections)
- BUDGET_ANALYSIS (user asks for budget analysis specifically based on their selections)
- RESET_DATA (user wants to clear all their data/history)
- CLARIFY_LOCATION (if the user is providing a city to clarify a previous ambiguous location search)
- UNKNOWN (if none of the above intents clearly match)

User Query: "{query}"

Strictly respond with only ONE of the keywords from the list.
Example:
User: "Find me a 3BHK in Delhi"
Intent: SEARCH_PROPERTY

User: "How to check property disputes?"
Intent: LEGAL_GUIDANCE

User: "Compare the properties I liked"
Intent: COMPARE_SELECTED

User: "Reset everything"
Intent: RESET_DATA

User: "In Bengaluru" (after a previous query like "2 bhk in Koramangala")
Intent: CLARIFY_LOCATION

Intent:
            """
        messages_for_llm.append({
            "role": "user",
            "parts": [{"text": prompt_text}]
        })
        print(f"[DEBUG] _determine_intent final messages to LLMConnector: {messages_for_llm}")


        # Define the response schema to force JSON output with a specific 'intent' field
        response_schema = {
            "type": "object",
            "properties": {
                "intent": {"type": "string", "enum": ["SEARCH_PROPERTY", "NEGOTIATE", "LEGAL_GUIDANCE", "MORTGAGE_RECOMMENDATION", "NEIGHBORHOOD_INSIGHTS", "MARKETING_DESCRIPTION", "COMPARE_SELECTED", "SELECTION_INSIGHTS", "BUDGET_ANALYSIS", "RESET_DATA", "CLARIFY_LOCATION", "UNKNOWN"]}
            },
            "required": ["intent"]
        }

        # Call LLM with the structured response schema
        try:
            llm_response = await self.llm_connector.call_llm_api(messages=messages_for_llm, response_schema=response_schema)
            print(f"[DEBUG] _determine_intent LLM RAW response (with schema): {llm_response}")

            if isinstance(llm_response, dict) and "intent" in llm_response:
                detected_intent = llm_response["intent"].strip().upper()
                print(f"[DEBUG] _determine_intent detected intent: {detected_intent}")
                return detected_intent
            else:
                print(f"⚠️ _determine_intent: LLM did not return expected JSON format or intent field: {llm_response}")
                return "UNKNOWN"
        except Exception as e:
            print(f"❌ _determine_intent error calling LLM: {e}")
            return "UNKNOWN" # Fallback to UNKNOWN on LLM error

    async def _get_enhanced_context(self, user_id: str = None) -> str:
        """Get user's selection history to enhance LLM responses"""
        if not user_id:
            print("[DEBUG] _get_enhanced_context: No user ID provided, returning empty string.")
            return ""

        try:
            selected_properties = load_selected_properties(user_id) # Load actual selected properties
            summary = get_selection_summary(user_id) # Get summary (cached or re-computed)
            print(f"[DEBUG] _get_enhanced_context: Selection summary: {summary}")

            if summary["total_selected"] == 0:
                print("[DEBUG] _get_enhanced_context: No properties selected, returning empty string.")
                return ""

            context = f"""
USER'S PROPERTY SELECTION HISTORY:
- Total Properties Selected: {summary.get('total_selected', 0)}
- Preferred Locations: {', '.join(summary.get('preferred_locations', []))}
- Price Range Interest: {', '.join(summary.get('price_range', []))}
- Bedroom Preferences: {summary.get('bedroom_preferences', [])}

RECENT SELECTIONS (brief overview):
"""
            # Iterate through actual selected properties for detailed overview, limit to a few
            for prop in selected_properties[:3]: # Limit to 3 most recent detailed ones
                context += f"""
• Property Name: {prop.get('name', 'Unknown')}
  Location: {prop.get('location', 'Unknown')}
  Price: ₹{prop.get('price', 'N/A')}
  Bedrooms: {prop.get('bedrooms', 'N/A')} BHK
  Area: {prop.get('areaSqFt', 'N/A')} sq ft
  Selected On: {prop.get('selected_at', 'Unknown')[:10]}
"""
            print(f"[DEBUG] _get_enhanced_context: Generated context:\n{context}")
            return context
        except Exception as e:
            print(f"[ERROR] _get_enhanced_context: Could not load user context: {e}")
            return ""

    def _extract_property_details_from_query_text(self, query_text: str) -> Dict:
        """
        Attempts to extract structured property details (like BHK, location)
        from a user's natural language query. Returns an empty dict if nothing found.
        """
        extracted_details = {}
        query_lower = query_text.lower()

        # 1. Extract Bedrooms (e.g., "2 bhk", "3bhk")
        bhk_match = re.search(r"(\d+)\s*bhk", query_lower)
        if bhk_match:
            extracted_details['bedrooms'] = int(bhk_match.group(1))
            print(f"[DEBUG Extractor] Extracted BHK: {extracted_details['bedrooms']}")

      
        location_match = re.search(r"(?:in|at|from)\s+([\w\s]+?)(?:\s*(?:for|with|about|price|cost|lakh|crore|\d+\s*(?:lakh|crore)|$))", query_lower)
        if location_match:
            location = location_match.group(1).strip()
            # Basic validation: ensure location is not just a common word related to negotiation
            if len(location) > 2 and not any(keyword in location for keyword in ["offer", "price", "negotiate", "lakh", "crore"]):
                extracted_details['location'] = location.title() # Capitalize for better readability
                print(f"[DEBUG Extractor] Extracted Location: {extracted_details['location']}")

 

        return extracted_details


    def extract_price_from_text(self, text: str) -> Optional[str]:
        """
        Extracts a price string (e.g., "85 lakhs", "1.2 crore") from text.
        This method is already defined in your code and seems suitable.
        """
        match = re.search(r"(\d+\.?\d*)\s*(lakh|lakhs|crore|cr)", text.lower())
        if match:
            value, unit = match.groups()
            unit_symbol = "Lakh" if "lakh" in unit else "Crore"
            return f"₹{value} {unit_symbol}"
        return None
    
    def _append_history(self, user_id: str, role: str, text: str):
        # Only append if text is not empty or just whitespace
        if text and text.strip(): 
            if user_id not in self.user_chat_history:
                self.user_chat_history[user_id] = []

            # Ensure consistent format for chat history: {'role': 'user/model', 'parts': [{'text': '...'}]}
            # Even if the source text is just a string, wrap it in 'parts' for LLMConnector compatibility
            # This check ensures we don't double-wrap if it's already in the correct format
            last_msg = self.user_chat_history[user_id][-1] if self.user_chat_history[user_id] else None
            if last_msg and last_msg.get('role') == role and last_msg.get('parts') and last_msg['parts'][0].get('text') == text:
                # Avoid appending duplicate messages, especially for sequential calls or retries
                print(f"[DEBUG] Skipping duplicate message append for user {user_id}, role {role}, text '{text[:50]}...'")
                return

            self.user_chat_history[user_id].append({
                "role": role,
                "parts": [{"text": text}] # Always store with 'parts' for consistency with LLMConnector
            })
        else:
            print(f"[DEBUG] Skipping appending empty or whitespace message to history for user {user_id}, role {role}.")


    async def process_query(self, query: str, user_id: str = None, property_details: Optional[dict] = None, target_negotiation_price: Optional[str] = None, income: Optional[float] = None, credit_score: Optional[int] = None, down_payment: Optional[float] = None, loan_amount: Optional[float] = None, property_type: Optional[str] = None, chat_history: Optional[List[Dict[str, Any]]] = None) -> dict:
        # Define intents as string constants for clarity
        INTENT_SEARCH_PROPERTY = "SEARCH_PROPERTY"
        INTENT_NEGOTIATE = "NEGOTIATE"
        INTENT_LEGAL_GUIDANCE = "LEGAL_GUIDANCE"
        INTENT_MORTGAGE_RECOMMENDATION = "MORTGAGE_RECOMMENDATION"
        INTENT_NEIGHBORHOOD_INSIGHTS = "NEIGHBORHOOD_INSIGHTS"
        INTENT_MARKETING_DESCRIPTION = "MARKETING_DESCRIPTION"
        INTENT_COMPARE_SELECTED = "COMPARE_SELECTED"
        INTENT_SELECTION_INSIGHTS = "SELECTION_INSIGHTS"
        INTENT_BUDGET_ANALYSIS = "BUDGET_ANALYSIS"
        INTENT_RESET_DATA = "RESET_DATA"
        INTENT_CLARIFY_LOCATION = "CLARIFY_LOCATION" # New intent
        INTENT_UNKNOWN = "UNKNOWN"
        
        last_assistant_response_type = None
        if chat_history:
            for msg in reversed(chat_history):
                if msg['role'] == 'assistant':
                    # ✅ Case 1: Structured assistant response
                    if isinstance(msg.get('data'), dict) and msg['data'].get('type') == 'clarify_location':
                        last_assistant_response_type = 'clarify_location'
                        break
                    # ✅ Case 2: Fallback text-based clarification detection
                    elif isinstance(msg.get("text"), str):
                        lower_text = msg["text"].lower()
                        if "multiple places named" in lower_text and "specify the city" in lower_text:
                            last_assistant_response_type = 'clarify_location'
                            break

        intent = await self._determine_intent(query, chat_history, user_id) 

        # ✅ Heuristic override if clarification was previously asked
        if last_assistant_response_type == 'clarify_location' and intent == "SEARCH_PROPERTY":
            if len(query.strip().split()) <= 2 and not any(kw in query.lower() for kw in ["bhk", "flat", "apartment", "house", "villa"]):
                print(f"[DEBUG] Heuristically re-classified intent to CLARIFY_LOCATION for query: {query}")
                intent = "CLARIFY_LOCATION"

        print(f"[DEBUG] Detected intent: {intent} from query: {query}")
        print(f"[DEBUG] User ID received: {user_id}")

        # ✅ Prevent enhanced context if clarification is active
        user_context = ""
        if intent != "CLARIFY_LOCATION":
            user_context = await self._get_enhanced_context(user_id)

        
    

        try:
            # Handle reset logic first as it clears history
            if intent == INTENT_RESET_DATA:
                clear_selected_properties(user_id)
                self.user_chat_history[user_id] = [] # Clear internal chat history
                self.last_ambiguous_query.pop(user_id, None) # Clear ambiguous query for this user
                return { # Return success status with info type data
                    "status": "success",
                    "data": {
                        "type": "info",
                        "data": "✅ Your selected properties and conversation history have been reset."
                    }
                }

           
            response_data: Dict[str, Any] = {} 

            if intent == INTENT_CLARIFY_LOCATION:
                print(f"[DEBUG] Received CLARIFY_LOCATION intent with user clarification: {query}") 
                original_ambiguous_query = self.last_ambiguous_query.get(user_id)  # Don't pop yet
                
                if original_ambiguous_query:
                    self._append_history(user_id, "user", query)

                    clarified_query = f"{original_ambiguous_query} in {query}"  # ✅ Combine query
                    print(f"[DEBUG] Clarified combined query: {clarified_query}")

                    search_result = await self.property_searcher.search_properties(clarified_query)

                    print(f"[DEBUG] Result type after clarification: {search_result.get('type')}")
                    if search_result.get("status") == "error":
                        self._append_history(user_id, "assistant", search_result.get('message', 'An error occurred during search clarification.'))
                        return search_result
                    elif search_result.get("type") == "clarify_location": 
                        clarification_message = search_result['data'].get(
                            'message',
                            "I'm still having trouble pinpointing the location. Could you provide the full address or a very specific landmark?"
                        )
                        self._append_history(user_id, "assistant", clarification_message)
                        response_data = {"type": "info", "data": clarification_message}
                        self.last_ambiguous_query[user_id] = original_ambiguous_query  # Retain if needed again
                    else:
                        response_data = search_result
                        self._append_history(user_id, "assistant", json.dumps(response_data.get('data', 'Search results provided.')))
                        self.last_ambiguous_query.pop(user_id, None)  # ✅ Clear only after successful clarification
                else:
                    print(f"[DEBUG] No original ambiguous query stored for user_id={user_id}")
                    response_data = {"type": "info", "data": "I'm not sure what location you're clarifying. Please tell me what you're looking for."}
                    self._append_history(user_id, "assistant", response_data['data'])


            elif intent == INTENT_SEARCH_PROPERTY:
                if not self.property_searcher:
                    response_data = {"type": "error", "data": "Property searcher not initialized."}
                else:
                    final_query_for_search = query
                    if last_assistant_response_type != 'clarify_location':
                        if user_context: # user_id check is already done in _get_enhanced_context
                            try:
                                summary_for_search = get_selection_summary(user_id)
                                if summary_for_search.get("total_selected", 0) > 0:
                                    pattern = summary_for_search.get("selection_pattern", "")
                                    final_query_for_search = f"{query} (User has shown interest in: {pattern})"
                            except Exception as e:
                                print(f"[DEBUG] Could not enhance query with user context for search: {e}")
                                
                    print(f"[DEBUG] Final query passed to property_searcher: {final_query_for_search}")
                    search_result = await self.property_searcher.search_properties(final_query_for_search)
                    # search_result is already formatted {"type": "...", "data": ...} or {"status": "error", "message": ...}
                    if search_result.get("status") == "error":
                        return search_result # Propagate backend error directly
                    elif search_result.get("type") == "clarify_location":
                        # Store the original query to be used after clarification
                        self.last_ambiguous_query[user_id] = query 
                        return {"status": "success", "data": search_result} 
                    else:
                        response_data = search_result 

            elif intent == INTENT_COMPARE_SELECTED:
                sub_module_result = await self._handle_property_comparison(user_id)
                if sub_module_result.get("status") == "error":
                    return sub_module_result 
                else:
                    response_data = sub_module_result 

            elif intent == INTENT_SELECTION_INSIGHTS:
                sub_module_result = await self._handle_selection_insights(user_id, query)
                if sub_module_result.get("status") == "error":
                    return sub_module_result
                else:
                    response_data = sub_module_result

            elif intent == INTENT_NEGOTIATE:
              
                prop_for_negotiation = property_details
                
                # If no specific property details came from the frontend, try to extract from the query
                extracted_from_query = self._extract_property_details_from_query_text(query)
                if extracted_from_query:
                    # Merge extracted details. If prop_for_negotiation was None, it becomes the extracted dict.
                    # If it had some data (e.g., from self.selected_property), extracted data updates it.
                    if prop_for_negotiation is None:
                        prop_for_negotiation = {}
                    prop_for_negotiation.update(extracted_from_query)

                # Ensure target_negotiation_price is populated from query if not provided
                if target_negotiation_price is None:
                    target_negotiation_price = self.extract_price_from_text(query)

                # --- DEBUG PRINTS to see what was extracted ---
                print(f"[DEBUG NEGOTIATE] Query: '{query}'")
                print(f"[DEBUG NEGOTIATE] prop_for_negotiation after extraction: {prop_for_negotiation}")
                print(f"[DEBUG NEGOTIATE] target_negotiation_price after extraction: {target_negotiation_price}")
                # --- END DEBUG PRINTS ---

                query_lower = query.lower()
                general_keywords = ["tactic", "how", "strategy", "respond", "advice", "reasonable offer", "general negotiation", "tips", "what should i do"]
                
                # Determine if the user is asking for general negotiation advice
                is_general_advice_request = any(kw in query_lower for kw in general_keywords)
                
                # Decision Logic for Negotiation Intent:
                if prop_for_negotiation and target_negotiation_price and not is_general_advice_request:
                    # Case 1: Specific property AND target price found, AND user is NOT asking for general advice.
                    # This is the ideal specific negotiation simulation.
                    self._append_history(user_id, "user", query) # Append current user query

                    negotiation_result_text = await self.negotiation_assistant.simulate_negotiation(
                        property_details=prop_for_negotiation, 
                        target_price=target_negotiation_price, 
                        chat_history=self.user_chat_history.get(user_id, []), # Use internal history
                        buyer_context=user_context
                    )
                    if negotiation_result_text:
                        self._append_history(user_id, "assistant", negotiation_result_text) 
                        response_data = {"type": "negotiate", "data": negotiation_result_text}
                    else:
                        response_data = {"type": "error", "data": f"Could not simulate negotiation for {target_negotiation_price}. Please provide more details."}
                elif is_general_advice_request: # If general advice is requested, and we've removed the function.
                
                    response_data = {"type": "negotiate", "data": "I specialize in simulating specific property negotiations. Please provide the property details and your offer if you'd like me to help with a specific scenario."}
                    self._append_history(user_id, "assistant", response_data['data'])
                elif prop_for_negotiation and not target_negotiation_price:
                    # Case 3: Specific property identified, but NO target price.
                    prop_desc = ""
                    if 'bedrooms' in prop_for_negotiation and 'location' in prop_for_negotiation:
                        prop_desc = f"the {prop_for_negotiation['bedrooms']} BHK property in {prop_for_negotiation['location']}"
                    elif 'location' in prop_for_negotiation:
                        prop_desc = f"the property in {prop_for_negotiation['location']}"
                    else:
                        prop_desc = "that property" # Fallback if only partial details
                        
                    response_data = {"type": "negotiate", "data": f"Okay, I can help negotiate for {prop_desc}. What is your target offer price for this property?"}
                    self._append_history(user_id, "assistant", response_data['data'])
                else:
                    # Case 4: Ambiguous. Negotiation intent, but neither specific property nor general advice keywords.
                    response_data = {"type": "negotiate", "data": "To help you negotiate, please specify the property (e.g., 'a 2 BHK in Koramangala') and your target offer."}
                    self._append_history(user_id, "assistant", response_data['data'])

            elif intent == INTENT_LEGAL_GUIDANCE:
                property_data = property_details or self.selected_property # Prefer direct arg, then selected_property
                # Attempt to extract location/city from query if not available in property_data
                if not property_data or not property_data.get("location"):
                    extracted_loc = self._extract_property_details_from_query_text(query).get('location')
                    if extracted_loc:
                        if not property_data: property_data = {}
                        property_data['location'] = extracted_loc

                location = property_data.get("location", "") if property_data else ""
                city = location.split(",")[-1].strip() if "," in location else "India" # Default to 'India' if no specific city in location string
                property_type_for_legal = property_data.get("property_type", "residential flat") if property_data else "property"

                result_text = await self.legal_guide.get_legal_guidance(query=query, property_type=property_type_for_legal, city=city, chat_history=self.user_chat_history.get(user_id, []))
                response_data = {"type": "legal_guidance", "data": result_text}
                
            elif intent == INTENT_MORTGAGE_RECOMMENDATION:
                property_data = property_details or self.selected_property 
                
                # Default values if not provided via API or extracted from query
                income_val = income or 1200000 
                credit_score_val = credit_score or 750
                # If property_data exists and has a price, use 20% of it for down_payment_val, else a default
                down_payment_val = down_payment or (normalize_price(property_data.get("price")) * 0.2 if property_data and property_data.get("price") else 2000000) 
                loan_amount_val = loan_amount or (normalize_price(property_data.get("price")) * 0.8 if property_data and property_data.get("price") else 8000000) 

                result_text = await self.mortgage_recommender.get_mortgage_recommendations(
                    income=income_val,
                    credit_score=credit_score_val,
                    down_payment=down_payment_val,
                    loan_amount=loan_amount_val,
                    property_type=property_type or (property_data.get("property_type", "apartment") if property_data else "apartment"),
                    chat_history=self.user_chat_history.get(user_id, []),
                    user_context=user_context
                )
                response_data = {"type": "mortgage_recommendation", "data": result_text}
                
            elif intent == INTENT_NEIGHBORHOOD_INSIGHTS:
                property_data = property_details or self.selected_property
                
                # Attempt to extract location from query if not available in property_data
                location_for_insights = property_data.get("location", "") if property_data else ""
                if not location_for_insights:
                    extracted_loc = self._extract_property_details_from_query_text(query).get('location')
                    if extracted_loc:
                        location_for_insights = extracted_loc

                city_parts = location_for_insights.split(",")
                city_for_insights = city_parts[-1].strip() if len(city_parts) > 1 else "your city" # Fallback if no specific city in location string
                
                # If still no location, prompt user
                if not location_for_insights:
                    response_data = {"type": "error", "data": "Please specify a location to get neighborhood insights (e.g., 'neighborhood insights for Koramangala')."}
                else:
                    result_text = await self.neighborhood_analyzer.get_neighborhood_insights(location=location_for_insights, city=city_for_insights, chat_history=self.user_chat_history.get(user_id, []))
                    response_data = {"type": "neighborhood_insights", "data": result_text}
                
            elif intent == INTENT_BUDGET_ANALYSIS:
                sub_module_result = await self._handle_selection_insights(user_id, query)
                if sub_module_result.get("status") == "error":
                    return sub_module_result 
                else:
                    response_data = {"type": "budget_analysis", "data": sub_module_result.get("data", "Could not perform budget analysis.")}

            elif intent == INTENT_MARKETING_DESCRIPTION:
                property_data = property_details or self.selected_property
                # Attempt to extract details from query if property_data is insufficient
                if not property_data or not (property_data.get('name') or property_data.get('location') or property_data.get('bedrooms')):
                    extracted_props = self._extract_property_details_from_query_text(query)
                    if extracted_props:
                        if not property_data: property_data = {}
                        property_data.update(extracted_props)

                if property_data and (property_data.get('name') or property_data.get('location')): # At least name or location is needed
                    result_text = await self.marketing_generator.generate_marketing_description(property_details=property_data, chat_history=self.user_chat_history.get(user_id, []))
                    response_data = {"type": "marketing_description", "data": result_text}
                else:
                    response_data = {"type": "error", "data": "Marketing description requires property context (name or location). Please select a property or provide its details."}

            elif intent == INTENT_UNKNOWN:
                print(f"[DEBUG] process_query received UNKNOWN intent: {intent}. Query: {query}")
                fallback_message_prompt = f"The user query '{query}' was not recognized as a specific intent. Provide a polite and helpful response, guiding them to ask about property search, comparison, legal, mortgage, neighborhood, marketing, or to reset their data. Keep it concise."
                # LLMConnector needs messages in the specific format, even for a single prompt
                fallback_response = await self.llm_connector.call_llm_api(messages=[{"role": "user", "parts": [{"text": fallback_message_prompt}]}])
                response_data = {"type": "info", "data": fallback_response or "I didn't understand that request. Could you please rephrase?"}
            else:
                # Catch-all for any other unexpected intent values not explicitly handled
                print(f"[ERROR] process_query: Unhandled intent '{intent}' for query '{query}'")
                response_data = {"type": "error", "data": f"Internal error: Unhandled intent '{intent}'."}


         
            if response_data.get("status") == "error":
                # If a sub-module returned an error status, propagate its message
                return {"status": "error", "message": response_data.get("data", "An unexpected error occurred in a sub-process.")}
            else:
                
                return {"status": "success", "data": response_data} 

        except Exception as e:
            import traceback
            print(f"[ERROR] Exception in process_query for query '{query}': {e}")
            print(f"Full traceback: {traceback.format_exc()}")
            return {"status": "error", "message": f"An internal server error occurred while processing your request: {e}. Please try again later."}

    async def _handle_property_comparison(self, user_id: str) -> dict:
        """Handle property comparison requests"""
        print(f"[DEBUG] _handle_property_comparison called with user_id: {user_id}")
        
        if not user_id:
            return {"status": "error", "message": "User ID required for property comparison."}
        
        try:
            # Load ALL selected properties
            all_selected_properties = load_selected_properties(user_id)
            
            # Filter out properties with status 'rejected'
            # We assume each property dictionary has a 'status' key.
            # If 'status' is not present, .get('status') will return None, which will not match 'rejected'.
            comparable_properties = [
                prop for prop in all_selected_properties 
                if prop.get('status') != 'rejected'
            ]
            
            # Check if there are at least 2 non-rejected properties to compare
            if len(comparable_properties) < 2:
                return {
                    "type": "compare_selected", 
                    "data": "You need at least 2 non-rejected properties to compare. Please select more properties or change the status of rejected ones to get detailed comparisons."
                }
            
            # Create comparison using LLM, using only the comparable_properties
            comparison_prompt = f"""
    Compare these {len(comparable_properties)} properties selected by the user (excluding rejected ones). Focus on key differences and benefits.
    """
            
            # Iterate through the filtered list (comparable_properties) for the prompt
            for i, prop in enumerate(comparable_properties[:5], 1):   # Limit to 5 for readability
                comparison_prompt += f"""
    Property {i}: {prop.get('name', 'Unknown')}
    • Location: {prop.get('location', 'N/A')}
    • Price: {prop.get('price', 'N/A')}
    • Size: {prop.get('bedrooms', 'N/A')} BHK, {prop.get('areaSqFt', 'N/A')} sq ft
    • Selected: {prop.get('selected_at', 'Unknown')[:10]}
    • Status: {prop.get('status', 'interested')}
    """
            
            comparison_prompt += """
    Provide a detailed comparison covering:
    1. Price comparison and value analysis
    2. Location advantages/disadvantages
    3. Property features comparison
    4. Investment potential
    5. Recommendation on which property(ies) to prioritize

    Instructions:
    - Provide the response in clean, numbered format using 1, 2, 3...
    - Do not use asterisks (*), bullet points, or markdown symbols.
    - Do not use paragraph-style explanations or bold text.
    - Keep each point clear, concise, and directly actionable.
    - Format the response as a list of insights or recommendations based on the user's selection pattern.

    """
            # Ensure messages list format for LLMConnector
            comparison_result = await self.llm_connector.call_llm_api(messages=[{"role": "user", "parts": [{"text": comparison_prompt}]}])
            
            if comparison_result:
                return {"type": "compare_selected", "data": comparison_result} 
            else:
                return {"status": "error", "message": "Could not generate property comparison at this time. LLM returned no content."}
            
        except Exception as e:
            import traceback
            print(f"[ERROR] _handle_property_comparison error: {e}")
            print(f"Full traceback: {traceback.format_exc()}")
            return {"status": "error", "message": f"Error comparing properties: {e}"}

    async def _handle_selection_insights(self, user_id: str, query: str) -> dict:
        """Handle requests for insights about user's selections"""
        print(f"[DEBUG] _handle_selection_insights called with user_id: {user_id}")
        
        if not user_id:
            return {"status": "error", "message": "User ID required for selection insights."}
        
        try:
            summary = get_selection_summary(user_id)
            
            if summary["total_selected"] == 0:
                return {
                    "type": "selection_insights",
                    "data": "You haven't selected any properties yet. Start exploring properties to get personalized insights about your preferences!"
                }
            
            insights_prompt = f"""
User Query: "{query}"

Analyze the user's property selection pattern and respond to their query:

SELECTION SUMMARY:
Total Properties Selected: {summary.get('total_selected', 0)}
Preferred Locations: {', '.join(summary.get('preferred_locations', []))}
Price Range Interest: {', '.join(summary.get('price_range', []))}
Bedroom Preferences: {summary.get('bedroom_preferences', [])}

USER CONTEXT:
{await self._get_enhanced_context(user_id)}
            
Provide insights addressing their specific question, including:
1. Pattern analysis of their selections
2. Budget and location preferences
3. Recommendations for next steps
4. Any specific advice related to their query
            
Instructions:
- Provide the response in clean, numbered format using 1, 2, 3...
- Do not use asterisks (*), bullet points, or markdown symbols.
- Do not use paragraph-style explanations or bold text.
- Keep each point clear, concise, and directly actionable.
- Format the response as a list of insights or recommendations based on the user's selection pattern.

"""
            insights = await self.llm_connector.call_llm_api(messages=[{"role": "user", "parts": [{"text": insights_prompt}]}])
            
            if insights:
                return {"type": "selection_insights", "data": insights}
            else:
                return {"status": "error", "message": "Could not generate selection insights at this time. LLM returned no content."}
            
        except Exception as e:
            import traceback
            print(f"[ERROR] _handle_selection_insights error: {e}")
            print(f"Full traceback: {traceback.format_exc()}")
            return {"status": "error", "message": f"Error generating insights: {e}"}