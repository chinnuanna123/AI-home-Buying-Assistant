import json
import re
from typing import List, Dict, Any, Optional
# The import must match the filename 'Google Search.py' exactly.
from utils.llm_connector import LLMConnector
from tools.google_search import search as google_search_tool
from starlette.concurrency import run_in_threadpool

class PropertySearch:
    def __init__(self, llm_connector: LLMConnector):
        self.llm_connector = llm_connector

    async def _extract_search_criteria(self, query: str) -> Dict[str, Any]:
        """
        Extracts structured search criteria from a natural language query using an LLM.
        This version will also handle ambiguous locations by asking the LLM to suggest cities.
        """
        response_schema = {
            "type": "object",
            "properties": {
                "location": {"type": "string"},
                "bedrooms": {"type": "integer"},
                "min_price": {"type": "number"},
                "max_price": {"type": "number"},
                "property_type": {"type": "string"},
                "keywords": {"type": "array", "items": {"type": "string"}},
                "is_ambiguous_location": {"type": "boolean", "description": "True if the location is likely ambiguous and needs city clarification."},
                "suggested_cities": {"type": "array", "items": {"type": "string"}, "description": "List of cities if location is ambiguous."}
            },
            "required": ["location"]
        }

        prompt = f"""
Extract structured property search criteria from the following query:
Query: "{query}"

CRITICAL INSTRUCTION:
- If the extracted location is a common neighborhood name (e.g., "Shastri Nagar", "Gandhi Nagar", "Indira Nagar"), check whether the query also includes a city name (e.g., "in Delhi", "in Ahmedabad").
- If the query includes a city name along with a common neighborhood, treat the location as unambiguous.
- Only set 'is_ambiguous_location' to true if the city is not specified clearly in the query.

Example 1 (Ambiguous):
User Query: "2 bhk in Shastri Nagar"
Expected Output: {{ "location": "Shastri Nagar", "bedrooms": 2, "is_ambiguous_location": true, "suggested_cities": ["Delhi", "Mumbai", "Pune", "Bengaluru", "Lucknow"] }}

Example 2 (Clear Location):
User Query: "3 bhk in Koramangala, Bangalore"
Expected Output: {{ "location": "Koramangala, Bangalore", "bedrooms": 3, "is_ambiguous_location": false, "suggested_cities": [] }}

Example 3 (Common name + city):
User Query: "2 bhk in Gandhi Nagar in Delhi"
Expected Output: {{ "location": "Gandhi Nagar, Delhi", "bedrooms": 2, "is_ambiguous_location": false, "suggested_cities": [] }}
"""
        try:
            result = await self.llm_connector.call_llm_api(
                messages=[{"role": "user", "parts": [{"text": prompt}]}],
                response_schema=response_schema
)
            print(f"[DEBUG] LLM extraction result: {result}")
            
            if isinstance(result, dict) and result.get("location"):
                return result
            else:
                # Fallback parsing if LLM fails or returns invalid format
                fallback_result = self._fallback_parse_query(query)
                # If fallback detects a common ambiguous name, manually set the flag
                ambiguous_names = ["shastri nagar", "indira nagar", "mohan nagar"] # Add more as needed
                if any(name in fallback_result.get("location", "").lower() for name in ambiguous_names):
                    fallback_result["is_ambiguous_location"] = True
                    fallback_result["suggested_cities"] = ["Delhi", "Bengaluru", "Ghaziabad", "Mumbai", "Hyderabad"] # Example common cities
                return fallback_result
        except Exception as e:
            print(f"[DEBUG] LLM extraction failed: {e}")
            
    
    def _fallback_parse_query(self, query: str) -> Dict[str, Any]:
        """
        Fallback regex-based method to parse the query when the LLM fails.
        """
        # Extract location (words after 'in' are a good heuristic)
        location_match = re.search(r'\bin\s+([a-zA-Z\s,]+?)(?:\s|$)', query, re.IGNORECASE)
        location = location_match.group(1).strip() if location_match else "Bengaluru"
        
        # Extract keywords for the search query
        keywords = []
        bhk_match = re.search(r'(\d+)\s*bhk', query, re.IGNORECASE)
        if bhk_match:
            keywords.append(f"{bhk_match.group(1)} BHK")
        
        if re.search(r'flat|apartment|villa', query, re.IGNORECASE):
            keywords.append(re.search(r'flat|apartment|villa', query, re.IGNORECASE).group(0))
            
        return {
            "location": location,
            "bedrooms": int(bhk_match.group(1)) if bhk_match else None,
            "property_type": keywords[-1] if keywords else "property"
        }

    async def search_properties(self, preferences_text: str, current_location_context: Optional[str] = None) -> Dict[str, Any]:
        """
        Orchestrates the property search:
        1. Extracts criteria from the user's query.
        2. Calls the Google Search tool.
        3. Formats the results for the application.
        """
        try:
            # Step 1: Understand the user's request
            criteria = await self._extract_search_criteria(preferences_text)
            location = criteria.get("location")
            bedrooms = criteria.get("bedrooms")
            ptype = criteria.get("property_type")
            is_ambiguous = criteria.get("is_ambiguous_location", False)
            suggested_cities = criteria.get("suggested_cities", [])

            # If location is ambiguous, return a special response type for clarification
            if is_ambiguous and not current_location_context:
                return {
                    "type": "clarify_location",
                    "data": {
                        "message": f"There are multiple places named '{location}'. Could you please specify the city)"
                        
                    }
                }

            # If a current_location_context is provided (meaning user clarified), append it to the location
            if current_location_context:
                location = f"{location}, {current_location_context}"
                print(f"[DEBUG] Clarified location used: {location}")

            # Step 2: Build a clean search query for the tool
            parts = []
            if bedrooms: parts.append(f"{bedrooms} BHK")
            if ptype: parts.append(ptype)
            parts.append(f"for sale in {location}")
            search_terms = " ".join(parts)

            print(f"[SEARCH] Executing search with query: '{search_terms}'")
            
            # Step 3: Call the search tool
            google_results = await run_in_threadpool(google_search_tool, [search_terms])

            # Step 4: Process the results
            if not google_results or not google_results[0].results:
                print("[DEBUG] No results from Google Search_tool. Returning a message.")
                return {"type": "info", "data": f"I couldn't find any properties for '{search_terms}'. Please try a different search."}

            properties = []
            for idx, res in enumerate(google_results[0].results[:5]):
                # Directly map the complete, structured data from the search tool.
                property_obj = {
                    "id": f"property_{idx+1}",
                    "name": res.title or "Untitled Property",
                    "location": res.location or location,
                    "price": res.price or "Price on request",
                    "bedrooms": res.bedrooms,
                    "bathrooms": res.bathrooms,
                    "areaSqFt": res.area_sqft,
                    "description": res.formatted_description or "No description available.",
                    "imageUrl": f"https://placehold.co/400x300/E0F2F7/000000?text=Property+{idx+1}",
                    "link": res.url or "#",
                    "property_type": res.property_type or "Residential",
                    "amenities": res.amenities,
                    "landmarks": res.landmarks
                }
                properties.append(property_obj)

            return {"type": "properties", "data": properties}

        except Exception as e:
            import traceback
            print(f"❌ Property search failed: {e}")
      
            print(f"❌ Full traceback:\n{traceback.format_exc()}")
            return {"type": "error", "message": f"Sorry, the property search encountered an error: {e}"}
