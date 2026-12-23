"""Your agent's tools (Days 6-7). Add each new tool to TOOLS."""
from langchain_core.tools import StructuredTool

from app.tools.example_tool import lookup_record, send_message
from app.tools.rag_tool import search_restaurant_knowledge
from app.tools.reservation_tools import find_available_tables, get_reservation_by_phone
from app.tools.save_reservation import save_reservation
from app.tools.send_whatsapp_message import send_whatsapp_message

get_reservation_by_phone_tool = StructuredTool.from_function(get_reservation_by_phone)
find_available_tables_tool = StructuredTool.from_function(find_available_tables)

TOOLS = [
    lookup_record,
    send_message,
    get_reservation_by_phone_tool,
    find_available_tables_tool,
    save_reservation,
    send_whatsapp_message,
    search_restaurant_knowledge,
]

# Tools that change something in the real world need a human "yes" first (Day 11).
NEEDS_APPROVAL = {"send_message", "send_whatsapp_message"}
