# routes/home_buying_routes.py

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional, List, Dict, Any
import traceback
import os
import json

# Import LLM-enhanced modules
from agents.home_buying_agent import HomeBuyingAgent
from modules.preference_manager import load_preferences, save_preferences
from modules.property_search import PropertySearch
from modules.selected_properties_manager import (
    save_selected_property,
    load_selected_properties,
    update_property_status,
    remove_selected_property,
    get_selection_summary
)
# --- MODIFICATION ---
# Simplified imports, as the route no longer needs internal helper functions.
# The 'search' from tools.google_search will be used by PropertySearch class directly.
# PerQueryResult is a Pydantic model and not directly used in routes.
# from tools.google_search import search, PerQueryResult 
# --- END MODIFICATION ---
from utils.llm_connector import LLMConnector

router = APIRouter()

# Pydantic models
class SearchRequest(BaseModel):
    query: str

class PropertyResponse(BaseModel):
    title: Optional[str]
    url: Optional[str]
    location: Optional[str]
    price: Optional[str]
    area_sqft: Optional[int]
    bedrooms: Optional[int]
    bathrooms: Optional[int]
    property_type: Optional[str]
    formatted_description: Optional[str]
    amenities: Optional[List[str]] = None
    landmarks: Optional[List[str]] = None

class SearchResponse(BaseModel):
    properties: List[PropertyResponse]

class ProcessQueryRequest(BaseModel):
    query: str
    user_id: Optional[str] = None
    property_details: Optional[Dict] = None
    target_negotiation_price: Optional[str] = None
    income: Optional[float] = None
    credit_score: Optional[int] = None
    down_payment: Optional[float] = None
    loan_amount: Optional[float] = None
    property_type: Optional[str] = None
    chat_history: Optional[List[Dict[str, Any]]] = None # Changed type to Any to accommodate 'parts' field

class PreferenceRequest(BaseModel):
    user_id: str
    preferences: Dict

class SelectPropertyRequest(BaseModel):
    user_id: str
    property_data: Dict[str, Any]

class UpdatePropertyStatusRequest(BaseModel):
    user_id: str
    selection_id: str
    status: str
    notes: Optional[str] = ""

class RemovePropertyRequest(BaseModel):
    user_id: str
    selection_id: str

# Initialize AI components
# Ensure LLMConnector uses the environment variable for API key
llm_connector = LLMConnector(api_key=os.getenv("GEMINI_API_KEY", ""), llm_provider="gemini")
home_buying_agent = HomeBuyingAgent(llm_connector)
# Inject the PropertySearch instance into the agent
home_buying_agent.property_searcher = PropertySearch(llm_connector)

# Search endpoint (Note: Current App.tsx primarily uses /process_query for AI search)
@router.post("/search", response_model=SearchResponse)
async def search_endpoint(request: SearchRequest):
    query_text = request.query.strip()
    if not query_text:
        raise HTTPException(status_code=400, detail="Query must not be empty")

    try:
        # Directly use the property_searcher from the agent for consistency
        # This will return {"type": "properties", "data": [...] } or {"type": "error", "message": "..."}
        search_result = await home_buying_agent.property_searcher.search_properties(query_text)

        if search_result.get("type") == "properties" and isinstance(search_result.get("data"), list):
            all_properties = []
            for p_data in search_result["data"]:
                all_properties.append(PropertyResponse(
                    title=p_data.get('name'), # Assuming 'name' from agent's property format
                    url=p_data.get('link'),
                    location=p_data.get('location'),
                    price=p_data.get('price'),
                    area_sqft=p_data.get('areaSqFt'),
                    bedrooms=p_data.get('bedrooms'),
                    bathrooms=p_data.get('bathrooms'),
                    property_type=p_data.get('property_type'),
                    formatted_description=p_data.get('description'),
                    amenities=p_data.get('amenities'),
                    landmarks=p_data.get('landmarks')
                ))
            return SearchResponse(properties=all_properties)
        else:
            # Handle cases where search_properties returns an error or no data
            raise HTTPException(status_code=404, detail=search_result.get("data", "No properties found or an error occurred during search."))

    except HTTPException as e:
        raise e # Re-raise explicit HTTPExceptions
    except Exception:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="Sorry, something went wrong processing your search request.")

# AI agent processing - CRITICAL CHANGE HERE
@router.post("/process_query")
async def process_user_query(request: ProcessQueryRequest):
    try:
        # Extract necessary data from the request body
        query = request.query
        user_id = request.user_id
        property_details = request.property_details
        target_negotiation_price = request.target_negotiation_price
        income = request.income
        credit_score = request.credit_score
        down_payment = request.down_payment
        loan_amount = request.loan_amount
        property_type = request.property_type
        chat_history = request.chat_history

        # Call the HomeBuyingAgent's process_query method
        # This method is now expected to return either:
        # 1. {"status": "success", "data": {"type": "...", "data": "..."}}
        # 2. {"status": "error", "message": "..."}
        agent_response = await home_buying_agent.process_query(
            query=query,
            user_id=user_id,
            property_details=property_details,
            target_negotiation_price=target_negotiation_price,
            income=income,
            credit_score=credit_score,
            down_payment=down_payment,
            loan_amount=loan_amount,
            property_type=property_type,
            chat_history=chat_history # Pass the entire chat history from frontend
        )

        # Directly return the agent's response.
        # The agent is now responsible for providing the correct 'status' and 'data/message' structure.
        print(f"[DEBUG] process_query route returning: {agent_response}")
        return agent_response

    except HTTPException as e:
        # Catch FastAPI's HTTPException (e.g., from validation errors) and re-raise it
        raise e
    except Exception as e:
        # Catch any other unexpected errors, log them, and return a generic 500 error
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"An unexpected server error occurred: {e}")

# Preferences
@router.post("/save_preferences")
async def save_user_preferences(request: PreferenceRequest):
    try:
        save_preferences(request.user_id, request.preferences)
        return {"status": "success", "message": "Preferences saved successfully."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error saving preferences: {e}")

@router.get("/load_preferences/{user_id}")
async def load_user_preferences(user_id: str):
    try:
        prefs = load_preferences(user_id)
        return {"status": "success", "data": prefs}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error loading preferences: {e}")

# Visit and Paperwork (mocked - these are simple placeholders)
@router.post("/book_visit")
async def book_visit_endpoint(property_details: Dict):
    return {"status": "success", "message": f"Visit for {property_details.get('name')} booked."}

@router.post("/handle_paperwork")
async def handle_paperwork_endpoint(property_details: Dict):
    return {"status": "success", "message": f"Paperwork for {property_details.get('name')} processed."}

# Property selection endpoints
@router.post("/select_property")
async def select_property_endpoint(request: SelectPropertyRequest):
    try:
        # save_selected_property now returns {"status": "success", "message": "..."} or {"status": "error", "message": "..."}
        result = save_selected_property(request.user_id, request.property_data)
        # Propagate the status and message directly
        return {"status": result["status"], "message": result["message"]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error selecting property: {e}")

@router.get("/selected_properties/{user_id}")
async def get_selected_properties(user_id: str):
    try:
        selected_properties = load_selected_properties(user_id)
        summary = get_selection_summary(user_id)
        # This format is fine for direct data retrieval from frontend
        return {"status": "success", "data": {"selected_properties": selected_properties, "summary": summary}}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error loading properties: {e}")

@router.post("/update_property_status")
async def update_property_status_endpoint(request: UpdatePropertyStatusRequest):
    try:
        # update_property_status now returns {"status": "success", "message": "..."} or {"status": "error", "message": "..."}
        result = update_property_status(request.user_id, request.selection_id, request.status, request.notes)
        # Propagate the status and message directly
        return {"status": result["status"], "message": result["message"]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error updating status: {e}")

@router.post("/remove_selected_property")
async def remove_selected_property_endpoint(request: RemovePropertyRequest):
    try:
        # remove_selected_property now returns {"status": "success", "message": "..."} or {"status": "error", "message": "..."}
        result = remove_selected_property(request.user_id, request.selection_id)
        # Propagate the status and message directly
        return {"status": result["status"], "message": result["message"]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error removing property: {e}")

# Get selection insights endpoint - Consistency update
@router.get("/selection_insights/{user_id}")
async def get_selection_insights(user_id: str):
    try:
        # Call the agent's insights handler directly for consistency in logic and output structure
        # The agent's _handle_selection_insights returns {"type": "selection_insights", "data": insights_text}
        # or {"status": "error", "message": "..."}
        agent_insights_response = await home_buying_agent._handle_selection_insights(user_id, "Get selection insights")
        
        # If the agent returned an error status, propagate it
        if agent_insights_response.get("status") == "error":
            raise HTTPException(status_code=500, detail=agent_insights_response.get("message", "Error getting insights."))
        
        # If successful, agent_insights_response is {"type": "selection_insights", "data": insights_text}
        # App.tsx expects {"status": "success", "data": {"insights": "..."}} from this specific route.
        # So we need to restructure it slightly here.
        insights_text = agent_insights_response.get("data", "No insights available.")
        
        # Fetch summary again if needed, or get it from agent_insights_response if the agent passed it.
        # For now, let's keep it simple and just pass the insights text.
        # App.tsx's `loadSelectionInsights` only uses `result.data.insights`.
        # The summary is fetched by App.tsx in `loadSelectedProperties`.

        return {"status": "success", "data": {"insights": insights_text}}

    except HTTPException as e:
        raise e
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error generating selection insights: {e}")

