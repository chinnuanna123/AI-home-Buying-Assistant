from utils.llm_connector import LLMConnector
import re

class NegotiationAssistant:
    """
    Handles real estate negotiation simulations and seller counteroffer predictions using LLM.
    """
    def __init__(self, llm_connector: LLMConnector):
        self.llm_connector = llm_connector

    def _format_history(self, chat_history: list[dict]) -> str:
        """
        Formats the external chat history passed from the main agent.
        This version correctly handles messages with 'parts' key.
        """
        formatted_messages = []
        for msg in chat_history or []:
            role = msg.get('role', 'user').capitalize() # Default to 'user' if role is missing
            
            # Standardize role for LLM: 'assistant' or 'model' becomes 'Model', 'user' remains 'User'
            if role.lower() == 'assistant':
                role = 'Model'
            elif role.lower() == 'user':
                role = 'User' # Ensure consistent capitalization

            message_text = ""
            if 'parts' in msg and isinstance(msg['parts'], list) and len(msg['parts']) > 0 and 'text' in msg['parts'][0]:
                message_text = msg['parts'][0]['text']
            elif 'text' in msg: # Fallback for older direct 'text' key format
                message_text = msg['text']
            else:
                # Log a warning for malformed messages and skip them
                print(f"[WARNING] Skipping malformed chat message in history: {msg}. Missing 'text' or 'parts'->'text'.")
                continue # Skip this message and move to the next one

            if message_text.strip(): # Only add if there's actual text content
                formatted_messages.append(f"{role}: {message_text}")
        return "\n".join(formatted_messages)

    def _parse_price_string(self, price_str: str) -> float:
        """Helper to convert price strings like '₹85 Lakhs' to a float in rupees."""
        if not price_str:
            return 0.0
        
        price_str = price_str.lower().replace("₹", "").replace(",", "").strip()
        
        # Regex to handle various formats: "85", "85 lakh", "1.5 crore"
        match = re.match(r"(\d+\.?\d*)\s*(cr|crore|lakh|lakhs)?", price_str)
        if not match:
            print(f"[NegotiationAssistant DEBUG] Could not parse price string: '{price_str}'")
            return 0.0

        value, unit = match.groups()
        value = float(value)

        if unit in ["cr", "crore"]:
            return value * 1_00_00_000
        elif unit in ["lakh", "lakhs"]:
            return value * 1_00_000
        else: # No unit, assume base unit (e.g., lakhs if context implies, or raw value)
            return value

    def _extract_previous_seller_counter(self, chat_history: list[dict]) -> dict:
        """
        Extracts the last suggested seller counter-offer from the *AI's* previous responses in chat history.
        This looks for the structured format from the AI's previous 'negotiate' output.
        """
        print("[NegotiationAssistant DEBUG] Entering _extract_previous_seller_counter")
        last_counter = None
        for i in range(len(chat_history) - 1, -1, -1): # Iterate backwards
            msg = chat_history[i]
            # Check if the message is from the assistant/model and has parts with text
            if msg.get('role', '').lower() in ['assistant', 'model'] and 'parts' in msg and msg['parts'] and 'text' in msg['parts'][0]:
                text_content = msg['parts'][0]['text']
                print(f"[NegotiationAssistant DEBUG] Checking AI message for previous offer: {text_content[:100]}...")
                
                # Look for the specific pattern "1. Suggested Offer Price: ₹X"
                offer_match = re.search(r"1\. Suggested Offer Price: (₹\d+[\d,\.]*\s*(?:Lakh|Lakhs|Crore|Cr)?)", text_content, re.IGNORECASE)
                if offer_match:
                    price_str = offer_match.group(1).strip()
                    parsed_price = self._parse_price_string(price_str)
                    print(f"[NegotiationAssistant DEBUG] Found previous AI suggested offer: {price_str} ({parsed_price})")
                    last_counter = {
                        "price_str": price_str,
                        "price_value": parsed_price
                    }
                    return last_counter # Return the most recent one
        print("[NegotiationAssistant DEBUG] No previous AI suggested offer found.")
        return None

    async def simulate_negotiation(
        self,
        property_details: dict,
        target_price: str, # This is the BUYER's *new* offer
        chat_history: list[dict], # Full chat history
        buyer_context: str = None
    ) -> str:
        """
        Simulates a negotiation scenario using provided chat history and buyer context.
        """
        print("[NegotiationAssistant DEBUG] Entering simulate_negotiation.")
        print(f"[NegotiationAssistant DEBUG] Raw chat_history length: {len(chat_history)}")

        # Extract the buyer's *new* offer from the target_price string directly
        new_buyer_offer_value = self._parse_price_string(target_price)

        # Extract previous *seller counter-offer* from history for comparison
        previous_seller_counter = self._extract_previous_seller_counter(chat_history)
        
        
        last_buyer_offer = None
      
        for i in range(len(chat_history) - 2, -1, -1): 
            msg = chat_history[i]
            if msg.get('role', '').lower() == 'user' and 'parts' in msg and msg['parts'] and 'text' in msg['parts'][0]:
                # Look for price patterns in the user's message
                price_matches = re.findall(r"(?:₹)?(\d+[\d.,]*)(\s*crore|\s*lakh|\s*cr|\s*lakhs)?", msg['parts'][0]['text'], re.IGNORECASE)
                if price_matches:
                    val, unit = price_matches[-1] # Take the last one found in that message
                    current_parsed_offer = self._parse_price_string(f"{val} {unit}")
                    last_buyer_offer = current_parsed_offer
                    print(f"[NegotiationAssistant DEBUG] Identified previous buyer offer from history: ₹{last_buyer_offer:,.0f}")
                    break # Found the last previous buyer offer, break the loop
        
        discount_percentage_info = ""
        # Calculate discount relative to the seller's *last counter-offer* if available
        if previous_seller_counter and previous_seller_counter['price_value'] > 0:
            diff = previous_seller_counter['price_value'] - new_buyer_offer_value
            if diff > 0:
                percentage = (diff / previous_seller_counter['price_value']) * 100
                discount_percentage_info = f"This is a discount of {percentage:.2f}% from the seller's last suggested price of {previous_seller_counter['price_str']}."
            elif diff < 0:
                percentage = (abs(diff) / previous_seller_counter['price_value']) * 100
                discount_percentage_info = f"This offer is {percentage:.2f}% *higher* than the seller's last suggested price of {previous_seller_counter['price_str']}."
            else:
                discount_percentage_info = "This offer matches the seller's last suggested price."
        elif last_buyer_offer and new_buyer_offer_value < last_buyer_offer:
             # If no seller counter, but buyer is lowering their own previous offer
             diff = last_buyer_offer - new_buyer_offer_value
             if last_buyer_offer > 0: # Avoid division by zero
                 percentage = (diff / last_buyer_offer) * 100
                 discount_percentage_info = f"This offer of ₹{new_buyer_offer_value:,.0f} is {percentage:.2f}% lower than your previous offer of ₹{last_buyer_offer:,.0f}."
             else:
                 discount_percentage_info = f"Your new offer of ₹{new_buyer_offer_value:,.0f} is lower than your previous one."


        formatted_history = self._format_history(chat_history) # Format the full history

        # Determine if this is the very first offer or a subsequent one
        is_first_offer = not bool(previous_seller_counter) and not bool(last_buyer_offer) # Check both previous seller counter and buyer offer history

        # Build the prompt dynamically based on whether it's a first offer or a counter
        offer_context_details = []
        if is_first_offer:
            offer_context_details.append("This is the buyer's *initial* offer.")
        else:
            if previous_seller_counter:
                offer_context_details.append(f"Seller's Previous Counter-Offer: {previous_seller_counter['price_str']}")
            if last_buyer_offer is not None: # Use 'is not None' for 0.0 case
                offer_context_details.append(f"Buyer's Last Offer: ₹{last_buyer_offer:,.0f}")

        offer_context_details.append(f"Buyer's NEW Offer: {target_price}")
        if discount_percentage_info:
            offer_context_details.append(discount_percentage_info)


        joined_offer_context = "\n".join(offer_context_details or ["No specific offer details"])
        user_message_content = (
            f"Negotiation Details:\n"
            f"• Property: {property_details.get('name', 'N/A')} in {property_details.get('location', 'N/A')}\n"
            f"• Asking Price: ₹{property_details.get('price', 'N/A')}\n"
            f"• Area: {property_details.get('areaSqFt', 'N/A')} sq.ft\n"
            f"• Bedrooms: {property_details.get('bedrooms', 'N/A')}\n\n"
            f"{joined_offer_context}\n\n"
            f"• Buyer Context: {buyer_context or 'No additional context'}\n"
        )



        prompt_template = """
You are a skilled real estate negotiation assistant for buyers in India.
Your goal is to help a buyer negotiate effectively with the seller.
want answers in line by line.Avoid use of Asterik symbols and dots.

Here is the conversation history:
{chat_history}

Analyze the "Negotiation Details" and provide a response that simulates the seller's perspective, suggests a *reasonable counter-offer* for the seller, and outlines negotiation tactics for the buyer.

---

Instructions:
- Respond only using numbered points (1, 2, 3...) in clean, line-separated format.
- Do not use paragraph-style answers. Keep each point in a single line or two.
- Avoid using bullet points, asterisks (*), dashes (-), or markdown.
- Do not bold or italicize any content.
- Keep the tone formal and clear.
- Keep each point concise and directly actionable.
1.  Reference Previous Offers: If there's a previous seller's counter-offer or buyer's offer in the history, refer to it directly. Calculate the percentage difference between the buyer's NEW offer and the *seller's last suggested offer* (if available) or the *asking price* (if it's the first offer).
2.  Simulate Seller Response: Briefly describe how the seller might perceive the buyer's new offer.
3.  Suggest Counter-Offer: Provide a "Suggested Offer Price" for the seller to counter with. This should be a realistic move, aiming for a favorable outcome for the buyer while keeping the negotiation alive.
4.  Negotiation Tactics: Give clear, actionable tactics for the buyer to use in response to the simulated seller's counter-offer.
5.  Walk-away Price: Advise the buyer on a "Walk-away Price" – the maximum they should consider paying.

6.  Closing Message: Add a polite, professional closing message.
7.  Structure: Respond concisely in the following format:

1. Suggested Offer Price: ₹X (with reason, referencing previous offers/asking price and discount percentage from seller's last offer/asking price)
2. Negotiation Tactics:
    - [Tactic 1]
    - [Tactic 2]
    - ...
3. Walk-away Price: ₹Y (with a brief justification)
4. Optional: Message to Seller (a general closing remark for the buyer, not literally a message to be sent to the seller)

Ensure all prices are in Indian Rupees (₹) and use "Lakhs" or "Crore" where appropriate (e.g., ₹85 Lakhs, ₹1.2 Crore).
"""

        prompt_text = prompt_template.format(chat_history=formatted_history, input=user_message_content)
        
        print(f"[NegotiationAssistant DEBUG] Final prompt for LLM:\n{prompt_text}")

        result = await self.llm_connector.call_llm_api(
            messages=[{"role": "user", "parts": [{"text": prompt_text}]}]
        )
        return result or "Could not simulate negotiation at this time."
