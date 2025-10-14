import os
import re
import threading
import time
import random
from dotenv import load_dotenv
from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    jsonify,
    make_response,
)
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user
import requests
import json
import anthropic
from collections import defaultdict
from typing import List, Dict, Any
from document_processors.claude_processor import ClaudeLikeDocumentProcessor
from document_processors.specific_folder_reader import ProjectDocumentProcessor, OperationsDocumentProcessor
#from visual_analyst import VisualizationAnalyst
from mcp_logic import (
    generate_table_description,
    detect_visualization_intent,
    discover_tools,
    parse_user_query,
    call_tool_with_sql,
    generate_llm_response,
    generate_visualization,
    call_mcp_tool,
)
import openai

load_dotenv()


request_tracker = defaultdict(list)
request_lock = threading.Lock()
openai_client = (
    openai.OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
    if os.getenv("OPENAI_API_KEY")
    else None
)
print("🔑  OpenAI client initialized:", openai_client is not None)


def is_rate_limited(user_id="default", max_requests=10, window_minutes=1):
    """Check if user is rate limited"""
    with request_lock:
        now = time.time()
        window_start = now - (window_minutes * 60)

        # Clean old requests
        request_tracker[user_id] = [
            req_time for req_time in request_tracker[user_id] if req_time > window_start
        ]

        # Check if over limit
        if len(request_tracker[user_id]) >= max_requests:
            return True

        # Add current request
        request_tracker[user_id].append(now)
        return False


def call_claude_with_retry(claude_client, messages, max_retries=3, base_delay=1):
    """Call Claude API with exponential backoff retry logic"""
    for attempt in range(max_retries):
        try:
            response = claude_client.messages.create(
                model="claude-3-5-sonnet-20241022",
                max_tokens=2000,
                temperature=0.1,
                messages=messages,
            )
            return response.content[0].text

        except Exception as e:
            if "429" in str(e) and attempt < max_retries - 1:
                # Exponential backoff with jitter
                delay = base_delay * (2**attempt) + random.uniform(0, 1)
                print(f"Rate limit hit,  in {delay:.2f} seconds...")
                time.sleep(delay)
                continue
            else:
                raise e

    return "Rate limit exceeded. Please try again in a few minutes."


app = Flask(__name__)
app.secret_key = "supersecretkey"
app.config["JSON_AS_ASCII"] = False

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"


# Initialize Anthropic client
try:
    claude_client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
    print("Claude client initialized successfully")
except Exception as e:
    print(f"Warning: Claude client not initialized: {e}")
    claude_client = None

# Cache for file contents and folder structure
file_content_cache = {}
folder_structure_cache = {}


# Dummy user model
class User(UserMixin):
    def __init__(self, id, username, password):
        self.id = id
        self.username = username
        self.password = password


users = {"admin": User(1, "admin", "password123")}


@login_manager.user_loader
def load_user(user_id):
    for user in users.values():
        if user.id == int(user_id):
            return user
    return None


def get_all_files_and_folders(http_server_url, max_files=50):
    """Get all files and explore folder structure"""
    try:
        # First, get all items (files and folders)
        response = requests.post(
            f"{http_server_url}/call_tool",
            json={
                "name": "search_gdrive_files",
                "arguments": {
                    "query": "",  # Empty query gets all supported files
                    "max_results": max_files,
                },
            },
        )

        if response.status_code == 200:
            result = response.json()
            if result.get("success"):
                files = result.get("data", [])
                print(f"Found {len(files)} files in Google Drive")
                return files

    except Exception as e:
        print(f"Error getting all files: {e}")

    return []


def get_comprehensive_file_list(http_server_url):
    """Get a comprehensive list of all accessible files"""
    all_files = []

    # Try different queries to catch more files
    search_queries = [
        "",  # All supported files
        "pdf",  # PDFs specifically
        "doc",  # Documents
        "sheet",  # Spreadsheets
        "csv",  # CSV files
        "project",  # Project-related files
        "plan",  # Planning documents
        "report",  # Reports
        "data",  # Data files
    ]

    seen_file_ids = set()

    for query in search_queries:
        try:
            response = requests.post(
                f"{http_server_url}/call_tool",
                json={
                    "name": "search_gdrive_files",
                    "arguments": {"query": query, "max_results": 30},
                },
            )

            if response.status_code == 200:
                result = response.json()
                if result.get("success"):
                    files = result.get("data", [])
                    for file in files:
                        if file["id"] not in seen_file_ids:
                            all_files.append(file)
                            seen_file_ids.add(file["id"])
        except Exception as e:
            print(f"Error searching with query '{query}': {e}")
            continue

    print(f"Comprehensive search found {len(all_files)} unique files")
    return all_files


def read_file_content(http_server_url, file_id, file_name):
    """Read and extract content from a specific file with caching"""

    # Check cache first
    if file_id in file_content_cache:
        print(f"Using cached content for: {file_name}")
        return file_content_cache[file_id]

    try:
        response = requests.post(
            f"{http_server_url}/call_tool",
            json={"name": "read_gdrive_file", "arguments": {"file_id": file_id}},
        )

        if response.status_code == 200:
            result = response.json()
            if result.get("success"):
                file_data = result.get("data", {})
                # Cache the result
                file_content_cache[file_id] = file_data
                print(f"Successfully read and cached: {file_name}")
                return file_data
            else:
                print(
                    f"Failed to read file {file_name}: {result.get('error', 'Unknown error')}"
                )
        else:
            print(f"HTTP error reading file {file_name}: {response.status_code}")
    except Exception as e:
        print(f"Error reading file {file_name}: {e}")

    return None


def extract_viz_data_from_response(response_text, query):
    """Extract real numerical data from your files for visualization"""
    import re

    viz_data = {}

    # Filter out metadata lines FIRST before any pattern matching
    lines = response_text.split("\n")
    filtered_lines = []

    skip_terms = [
        "iterative",
        "analysis complete",
        "files accessed",
        "session total",
        "iteration",
        "successfully processed",
        "based on analysis",
    ]

    for line in lines:
        if not any(term in line.lower() for term in skip_terms):
            filtered_lines.append(line)

    clean_text = "\n".join(filtered_lines)

    # Now extract from clean text

    # Pattern 1: Markdown list with dollar amounts
    # Matches: - **Project Cost**: $3,648,615
    list_pattern = (
        r"[-\*]\s*\*?\*?([A-Za-z][A-Za-z\s]{2,40}?)\*?\*?:\s*\$?([\d,]+(?:\.\d+)?)"
    )
    list_matches = re.findall(list_pattern, clean_text)

    if list_matches:
        print(f"Found {len(list_matches)} list items with values")
        for name, value_str in list_matches:
            name = name.strip()
            # Skip metadata-like names
            if len(name) > 5 and not any(skip in name.lower() for skip in skip_terms):
                try:
                    value = float(value_str.replace(",", ""))
                    if value > 1000:  # Reasonable threshold for project costs
                        if "markdown_list_data" not in viz_data:
                            viz_data["markdown_list_data"] = {}
                        viz_data["markdown_list_data"][name] = value
                        print(f"  Extracted: {name} = ${value:,.0f}")
                except ValueError:
                    continue

    # Pattern 2: Table format (if present)
    table_pattern = (
        r"\|\s*([A-Za-z][A-Za-z\s\-\.]{3,40}?)\s*\|\s*\$?([\d,]+(?:\.\d+)?)\s*\|"
    )
    table_matches = re.findall(table_pattern, clean_text)

    if table_matches:
        print(f"Found {len(table_matches)} table rows")
        for name, value_str in table_matches:
            name = name.strip()
            if len(name) > 3 and not any(skip in name.lower() for skip in skip_terms):
                try:
                    value = float(value_str.replace(",", ""))
                    if value > 100:  # Reasonable threshold
                        if "table_data" not in viz_data:
                            viz_data["table_data"] = {}
                        viz_data["table_data"][name] = value
                except ValueError:
                    continue

    return viz_data if viz_data else None


def extract_text_content(file_data, max_length=8000):
    """Extract readable text from file data with better formatting"""
    if not file_data or "content" not in file_data:
        return ""

    content = file_data["content"]
    file_type = content.get("type", "unknown")

    text = ""

    if file_type == "pdf":
        text = content.get("content", "")
    elif file_type in ["csv", "excel"]:
        # Better formatting for spreadsheet data
        data = content.get("data", [])
        columns = content.get("columns", [])
        shape = content.get("shape", [0, 0])

        text += f"Spreadsheet Data ({shape[0]} rows, {shape[1]} columns)\n"
        text += "=" * 50 + "\n"

        if columns:
            text += f"Columns: {', '.join(columns)}\n\n"

        if data:
            text += "Data Sample:\n"
            for i, row in enumerate(data[:15]):  # More rows for better context
                row_items = []
                for k, v in row.items():
                    if v is not None and str(v).strip():
                        row_items.append(f"{k}: {v}")
                if row_items:
                    text += f"Row {i + 1}: {', '.join(row_items)}\n"

        # Include summary statistics if available
        summary = content.get("summary", {})
        if summary:
            text += "\nStatistical Summary:\n"
            for col, stats in summary.items():
                if isinstance(stats, dict):
                    text += f"{col}: mean={stats.get('mean', 'N/A')}, max={stats.get('max', 'N/A')}, min={stats.get('min', 'N/A')}\n"

    elif file_type in ["docx", "txt"]:
        text = content.get("content", "")
    elif file_type == "pptx":
        slides = content.get("slides", [])
        text += f"PowerPoint Presentation ({len(slides)} slides)\n"
        text += "=" * 50 + "\n"
        for slide in slides:
            text += f"Slide {slide.get('slide', '')}: {slide.get('content', '')}\n\n"
    elif file_type == "json":
        text = content.get("content", "")
    elif file_type == "xml":
        preview = content.get("preview", [])
        text = "\n".join(preview)

    # Clean and limit the text
    text = text.strip()
    if len(text) > max_length:
        text = text[:max_length] + "\n\n[Content truncated due to length...]"

    return text


def generate_intelligent_response(user_query, file_contents):
    """Use Claude API to generate intelligent response with better formatting"""

    if not claude_client:
        return "Claude API service not available. Please check your ANTHROPIC_API_KEY."

    # Prepare context from file contents
    context = "=== DOCUMENT LIBRARY ===\n\n"

    for i, file_info in enumerate(file_contents[:15], 1):
        context += f"DOCUMENT {i}: {file_info['file_name']}\n"
        context += f"Type: {file_info['file_type'].upper()}\n"
        context += f"Content:\n{file_info['content'][:4000]}\n"
        context += "\n" + "=" * 60 + "\n\n"

    # Use enhanced prompt
    enhanced_prompt = enhance_claude_prompt(user_query, context)

    try:
        messages = [{"role": "user", "content": enhanced_prompt}]
        return call_claude_with_retry(claude_client, messages)

    except Exception as e:
        print(f"Error calling Claude API: {e}")
        return f"I encountered an error while analyzing the documents: {str(e)}"


def enhance_claude_prompt(user_query, context):
    """
    Enhance the prompt to encourage proper formatting
    """

    enhanced_prompt = f"""You are a professional document analyst. When presenting information, use proper formatting:

- Use markdown tables for tabular data
- Use bullet points for lists
- Use headers (##, ###) for sections
- Use **bold** for important information
- Use code blocks for any technical data

USER QUESTION: {user_query}

DOCUMENT CONTEXT:
{context}

Please provide a well-formatted response that makes good use of tables, headers, and lists where appropriate. If you need to present data in rows and columns, always use markdown table format like:

| Column 1 | Column 2 | Column 3 |
|----------|----------|----------|
| Data 1   | Data 2   | Data 3   |

Response:"""

    return enhanced_prompt


@app.route("/", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form["username"]
        password = request.form["password"]
        if not username or not password:
            flash("Please provide both username and password", "danger")
            return render_template("login.html")

        user = users.get(username)
        if user and user.password == password:
            login_user(user)
            return redirect(url_for("categories"))  # Changed from "dashboard"
        else:
            flash("Invalid username or password", "danger")

    return render_template("login.html")


@app.route("/categories")
@login_required
def categories():
    return render_template("categories.html")


@app.route("/dashboard/<category>")
@login_required
def dashboard(category):
    # Define ALL departments for each category (9 total)
    category_departments = {
        "public_services": [
            {"name": "FTB", "key": "ftb", "icon": "ftb.jpeg"},
            {"name": "Dept of Motor Vehicles", "key": "dmv", "icon": "dmv.jpeg"},
            {"name": "City of San Jose", "key": "sanjose", "icon": "sanjose.jpeg"},
            {"name": "Employment Development Dept", "key": "edd", "icon": "edd.jpeg"},
            {"name": "CalPERS", "key": "calpers", "icon": "calpers.jpeg"},
            {"name": "CDFA", "key": "cdfa", "icon": "cdfa.jpeg"},
            {
                "name": "Office of Energy Infrastructure",
                "key": "energy",
                "icon": "energy.jpeg",
            },
            {"name": "Fi$cal", "key": "fiscal", "icon": "fiscal.jpeg"},
            {
                "name": "Rancho Cordova",
                "key": "ranchocordova",
                "icon": "ranchocordova.jpeg",
            },
        ],
        "energy": [
            {"name": "FTB", "key": "ftb", "icon": "ftb.jpeg"},
            {"name": "Dept of Motor Vehicles", "key": "dmv", "icon": "dmv.jpeg"},
            {"name": "City of San Jose", "key": "sanjose", "icon": "sanjose.jpeg"},
            {"name": "Employment Development Dept", "key": "edd", "icon": "edd.jpeg"},
            {"name": "CalPERS", "key": "calpers", "icon": "calpers.jpeg"},
            {"name": "CDFA", "key": "cdfa", "icon": "cdfa.jpeg"},
            {
                "name": "Office of Energy Infrastructure",
                "key": "energy",
                "icon": "energy.jpeg",
            },
            {"name": "Fi$cal", "key": "fiscal", "icon": "fiscal.jpeg"},
            {
                "name": "Rancho Cordova",
                "key": "ranchocordova",
                "icon": "ranchocordova.jpeg",
            },
        ],
        "health": [
            {"name": "FTB", "key": "ftb", "icon": "ftb.jpeg"},
            {"name": "Dept of Motor Vehicles", "key": "dmv", "icon": "dmv.jpeg"},
            {"name": "City of San Jose", "key": "sanjose", "icon": "sanjose.jpeg"},
            {"name": "Employment Development Dept", "key": "edd", "icon": "edd.jpeg"},
            {"name": "CalPERS", "key": "calpers", "icon": "calpers.jpeg"},
            {"name": "CDFA", "key": "cdfa", "icon": "cdfa.jpeg"},
            {
                "name": "Office of Energy Infrastructure",
                "key": "energy",
                "icon": "energy.jpeg",
            },
            {"name": "Fi$cal", "key": "fiscal", "icon": "fiscal.jpeg"},
            {
                "name": "Rancho Cordova",
                "key": "ranchocordova",
                "icon": "ranchocordova.jpeg",
            },
        ],
    }

    departments = category_departments.get(category, [])
    category_names = {
        "public_services": "Public Services",
        "energy": "Energy",
        "health": "Health",
    }

    return render_template(
        "dashboard.html",
        departments=departments,
        category_name=category_names.get(category, "Unknown"),
    )


@app.route("/ftb")
@login_required
def ftb():
    return render_template("ftb.html")


@app.route("/oops")
@login_required
def oops():
    return render_template("oops.html")


@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))


import mcp_logic


@app.route("/insights")
@login_required
def insights():
    return render_template("insights.html")


@app.route("/insights_api", methods=["POST"])
@login_required
def insights_api():
    try:
        query = request.json.get("query")
        if not query:
            return jsonify({"answer": "Please enter a valid query."})

        # --- Intercept the meta-query BEFORE calling the LLM ---
        if "list" in query.lower() and (
            "tool" in query.lower()
            or "database" in query.lower()
            or "source" in query.lower()
        ):
            mcp_server_url = os.environ.get("MCP_SERVER_URL", "http://0.0.0.0:8080")
            available_tools = mcp_logic.discover_tools(mcp_server_url)

            # Use the new function to format the list
            formatted_list = mcp_logic.list_available_tools(available_tools)

            return jsonify({"answer": formatted_list})

        mcp_server_url = os.environ.get("MCP_SERVER_URL", "http://localhost:8000")
        available_tools = mcp_logic.discover_tools(mcp_server_url)
        if not available_tools:
            available_tools = {
                "Bigquery_Customer": "Customer data queries",
                "Cloud_SQL_Product": "Product catalog queries",
                "SAP_Hana_Sales": "Sales transaction queries",
                "Oracle_CustomerFeedback": "Customer feedback queries",
                "amazon_redshift_CustomerCallLog": "Customer service call logs",
            }

        parsed = mcp_logic.parse_user_query(query, available_tools)
        if "error" in parsed:
            return jsonify({"answer": parsed["error"]})

        tool = parsed.get("tool")
        sql = parsed.get("sql")

        if not tool or not sql:
            return jsonify(
                {"answer": "Could not parse your query. Please try rephrasing."}
            )

        data = mcp_logic.call_tool_with_sql(tool, sql, mcp_server_url)

        answer = None
        html_table = None
        viz_data = None
        has_visualization = False

        if data.get("rows") and len(data["rows"]) > 0:
            try:
                import pandas as pd

                df = pd.DataFrame(data["rows"])
                answer = mcp_logic.generate_table_description(
                    df, data, "read", tool, query
                )

                # FIX: Remove dual color tone and display all records
                headers = "".join([f"<th>{col}</th>" for col in df.columns])
                rows = "".join(
                    [
                        f"<tr>{''.join([f'<td>{value}</td>' for value in row])}</tr>"
                        for row in df.values  # Removed .head(50) to show all records
                    ]
                )

                html_table = f"""
                    <div class="mt-2 table-responsive">
                        <table class="table table-hover" id="data-table">
                            <thead>
                                <tr>{headers}</tr>
                            </thead>
                            <tbody>
                                {rows}
                            </tbody>
                        </table>
                    </div>
                """

                if mcp_logic.detect_visualization_intent(query) == "Yes":
                    viz_data = mcp_logic.generate_visualization(
                        data.get("rows"), query, tool
                    )

                    if viz_data:
                        has_visualization = True
                    else:
                        print(
                            "No visualization data found for this query despite intent."
                        )
                        if answer is None:
                            answer = ""
                        answer += "\n\n⚠️ I was unable to generate a visualization for this request."

            except Exception as e:
                print(f"Error processing DataFrame or visualization: {e}")
                import traceback

                traceback.print_exc()
                answer = f"Successfully retrieved {data.get('row_count', 0)} records from the database."
                html_table = f"<div class='alert alert-info'>Data retrieved successfully. Total records: {data.get('row_count', 0)}</div>"
        else:
            answer = mcp_logic.generate_llm_response(data, "read", tool, query)
            html_table = (
                "<div class='alert alert-warning'>No data found for your query.</div>"
            )

        return jsonify(
            {
                "answer": answer or "Query processed successfully.",
                "html_table": html_table,
                "visualization": viz_data,
                "has_visualization": has_visualization,
            }
        )

    except Exception as e:
        print(f"Error in insights_api: {e}")
        import traceback

        traceback.print_exc()
        return jsonify({"answer": f"System error: {str(e)}"})


project_processor = None
operations_processor = None


@app.route("/qa_projects")
@login_required
def qa_projects():
    """Project Management QA Chat"""
    return render_template("qa_chat_projects.html")


@app.route("/qa_operations")
@login_required
def qa_operations():
    """Operations QA Chat"""
    return render_template("qa_chat_operations.html")


MCP_GDRIVE_URL = os.getenv("MCP_GDRIVE_URL", "http://127.0.0.1:8000")


@app.route("/qa_api", methods=["POST"])
@login_required
def qa_api():
    global project_processor

    try:
        query = request.json.get("query")
        print(f"📝 Step 1: Received query: '{query}'")

        if query == "__INITIALIZE_DISCOVERY__":
            print("🔧 Step 2: Initializing new processor for discovery")
            if project_processor is None:
                project_processor = ClaudeLikeDocumentProcessor(
                    MCP_GDRIVE_URL, claude_client
                )

            # Actually trigger the document discovery
            print("📁 Forcing document awareness initialization...")
            if (
                "document_catalog" not in project_processor.session_context
                or not project_processor.session_context.get("document_catalog")
            ):
                discovered = project_processor._initialize_document_awareness()
                total_files = project_processor.session_context.get(
                    "total_documents_available", 0
                )

                return jsonify(
                    {
                        "answer": f"Discovery complete: {total_files} documents cataloged",
                        "status": "ready",
                        "files_discovered": total_files,
                    }
                )
            else:
                total_files = project_processor.session_context.get(
                    "total_documents_available", 0
                )
                return jsonify(
                    {
                        "answer": f"Already initialized: {total_files} documents available",
                        "status": "ready",
                        "files_discovered": total_files,
                    }
                )

        if not query or not query.strip():
            return jsonify({"answer": "Please provide a valid question."})

        if project_processor is None:
            print("🔧 Step 2: Initializing new processor")
            project_processor = ClaudeLikeDocumentProcessor(
                MCP_GDRIVE_URL, claude_client
            )
        else:
            print(
                f"📄 Step 2: Using existing processor - {len(project_processor.session_context.get('files_mentioned', {}))} files"
            )

        # Process query
        print("⚡ Step 3: Processing query...")
        # response = project_processor.process_query_iteratively(query)
        try:
            response = project_processor.process_query_iteratively(query)
            ...
        except Exception as e:
            print(f"❌ Error in qa_api: {e}")
            import traceback

            traceback.print_exc()
            return jsonify(
                {
                    "answer": f"System error: {str(e)}",
                    "html_visualization": None,
                    "has_visualization": False,
                    "source": "error",
                }
            ), 500

        print(f"📝 Step 4: Response length: {len(response)} chars")

        # Check what data is actually being extracted
        should_visualize = detect_visualization_intent(query) == "Yes" or any(
            keyword in query.lower()
            for keyword in ["budget", "cost", "project", "data", "numbers"]
        )
        print(f"🎯 Step 5: Should visualize: {should_visualize}")

        html_visualization = None
        viz_data = None  # Initialize outside the if block

        # USE THE SAME APPROACH AS OPERATIONS
        if should_visualize:
            # First try the main extraction method
            viz_data = project_processor._extract_numerical_data_from_response(response)

            # If that fails, try the fallback method
            if not viz_data:
                viz_data = extract_viz_data_from_response(response, query)
                print(f"Using fallback extraction method")

            if viz_data:
                total_items = sum(
                    len(v) if isinstance(v, dict) else 1 for v in viz_data.values()
                )
                print(
                    f"Visualization extracting {total_items} data points from final response"
                )

                try:
                    # Convert to MCP format (same as operations)
                    data_rows = []
                    for pattern_name, data_dict in viz_data.items():
                        if isinstance(data_dict, dict):
                            for item_name, value in data_dict.items():
                                data_rows.append(
                                    {
                                        "category": pattern_name.replace(
                                            "_", " "
                                        ).title(),
                                        "item": item_name,
                                        "value": value,
                                    }
                                )

                    if data_rows:
                        source_label = (
                            "Projects_GoogleDrive_Fallback"
                            if not project_processor._extract_numerical_data_from_response(
                                response
                            )
                            else "Projects_GoogleDrive"
                        )
                        html_visualization = mcp_logic.generate_visualization(
                            data_rows, query, source_label
                        )
                        print(
                            f"Generated project visualization: {html_visualization is not None}"
                        )
                    else:
                        print("No valid data rows created for visualization")
                        html_visualization = None
                except Exception as viz_error:
                    print(f"Project visualization error: {viz_error}")
                    html_visualization = None
            else:
                print("No project visualization data found in response")
                # Debug: print first 300 chars of response to see what we're working with
                print(f"Response preview: {response[:300]}")

        print(
            "DEBUG returning response type:",
            type(response),
            "value preview:",
            str(response)[:200],
        )
        print(f"\n=== FINAL RESPONSE DEBUG ===")
        print(f"Response length: {len(response)}")
        print(f"Response preview: {response[:500]}")
        if viz_data:
            print(f"Viz data keys: {list(viz_data.keys())}")
            for key, value in viz_data.items():
                if isinstance(value, dict):
                    print(
                        f"  {key}: {len(value)} items - Sample: {list(value.items())[:3]}"
                    )
        print(f"=== END DEBUG ===\n")

        if isinstance(response, str):
            response = response.encode("utf-8", errors="ignore").decode(
                "utf-8", "ignore"
            )
            response = response.replace("\x00", "")
            response = response.replace("\r\n", "\n").replace("\r", "\n")

        # Use make_response for explicit UTF-8 encoding
        from flask import make_response

        html_table = None
        if "table" in response.lower() or "|" in response:
            html_table = extract_and_format_table(response)

        response_data = {
            "answer": response,
            "html_table": html_table,
            "html_visualization": html_visualization,
            "has_visualization": html_visualization is not None,
            "source": "projects_drive_with_mcp_viz",
        }

        resp = make_response(jsonify(response_data))
        resp.headers["Content-Type"] = "application/json; charset=utf-8"
        return resp

    except Exception as e:
        print(f"❌ Error: {e}")
        import traceback

        error_trace = traceback.format_exc()
        print(f"Stack trace: {error_trace}")

        with open("/tmp/qa_api_errors.log", "a") as f:
            f.write(f"{time.ctime()} - Error: {e}\n")
            f.write(f"Traceback: {error_trace}\n\n")

        return jsonify(
            {
                "answer": f"System error: {str(e)}",
                "html_visualization": None,
                "has_visualization": False,
                "source": "error",
            }
        ), 500  # Include status code for errors


@app.route("/qa_operations_api", methods=["POST"])
@login_required
def qa_operations_endpoint():
    """Operations QA with Google Drive processing + MCP visualizations"""
    global operations_processor

    try:
        query = request.json.get("query")

        if query == "__INITIALIZE_DISCOVERY__":
            print("🔧 Initializing operations discovery...")
            if operations_processor is None:
                operations_processor = OperationsDocumentProcessor(
                    MCP_GDRIVE_URL, claude_client
                )

            # Trigger document discovery
            print("📁 Forcing operations document awareness initialization...")
            if (
                "document_catalog" not in operations_processor.session_context
                or not operations_processor.session_context.get("document_catalog")
            ):
                discovered = operations_processor._initialize_document_awareness()
                total_files = operations_processor.session_context.get(
                    "total_documents_available", 0
                )

                return jsonify(
                    {
                        "answer": f"Discovery complete: {total_files} tax documents cataloged",
                        "status": "ready",
                        "files_discovered": total_files,
                    }
                )
            else:
                total_files = operations_processor.session_context.get(
                    "total_documents_available", 0
                )
                return jsonify(
                    {
                        "answer": f"Already initialized: {total_files} documents available",
                        "status": "ready",
                        "files_discovered": total_files,
                    }
                )

        if not query or not query.strip():
            return jsonify({"answer": "Please provide a valid question."})

        print(f"\n=== OPERATIONS QA (DRIVE + MCP VIZ) ===")
        print(f"User query: '{query}'")

        http_server_url = MCP_GDRIVE_URL

        if not claude_client:
            return jsonify({"answer": "Claude API service not available."})

        # Initialize operations processor for Google Drive access
        if operations_processor is None:
            operations_processor = OperationsDocumentProcessor(
                http_server_url, claude_client
            )
            print("New operations session started with OperationsDocumentProcessor")
        else:
            print(
                f"Continuing operations session - {len(operations_processor.session_context['files_mentioned'])} files in context"
            )

        # Process query using Google Drive document processor
        print("Processing operations query with Google Drive access...")
        response = operations_processor.process_query_iteratively(query)

        # Try to extract visualization data from the response
        viz_data = operations_processor._extract_numerical_data_from_response(response)
        html_table = None
        html_visualization = None

        # If we have tabular data in the response, try to create an HTML table
        if "table" in response.lower() or "|" in response:
            html_table = extract_and_format_table(response)

        # Generate visualization using MCP logic if data is available
        if viz_data:
            print(f"Found visualization data: {list(viz_data.keys())}")

            html_visualization = mcp_logic.generate_visualization(
                viz_data, query, "Operations_GoogleDrive"
            )

        else:
            print("No operations visualization data found")

        if isinstance(response, str):
            response = response.encode("utf-8", errors="ignore").decode(
                "utf-8", "ignore"
            )
            response = (
                response.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
            )

        # Use make_response for explicit UTF-8 encoding
        from flask import make_response

        response_data = {
            "answer": response,
            "html_table": html_table,
            "html_visualization": html_visualization,
            "has_visualization": html_visualization is not None,
            "source": "projects_drive_with_mcp_viz",
        }

        resp = make_response(jsonify(response_data))
        resp.headers["Content-Type"] = "application/json; charset=utf-8"
        return resp

    except Exception as e:
        print(f"Error in operations processing: {e}")
        import traceback

        traceback.print_exc()
        return jsonify(
            {
                "answer": f"System error: {str(e)}",
                "html_table": None,
                "html_visualization": None,
                "has_visualization": False,
                "source": "error",
            }
        ), 500


def extract_and_format_table(response_text):
    """Extract table data from response text and format as HTML"""
    lines = response_text.split("\n")
    table_lines = []

    # Look for lines that contain table-like data (with | separators)
    for line in lines:
        if "|" in line and len(line.split("|")) >= 3:
            # Clean up the line
            cleaned_line = line.strip()
            if cleaned_line and not all(c in "|-= " for c in cleaned_line):
                table_lines.append(cleaned_line)

    if len(table_lines) >= 2:  # Need at least header + 1 data row
        try:
            # Process the first line as headers
            headers = [h.strip() for h in table_lines[0].split("|") if h.strip()]

            # Process remaining lines as data
            rows = []
            for line in table_lines[1:]:
                cells = [c.strip() for c in line.split("|") if c.strip()]
                if len(cells) == len(headers):  # Only include properly formatted rows
                    rows.append(cells)

            if rows:
                # Build HTML table
                headers_html = "".join([f"<th>{h}</th>" for h in headers])
                rows_html = "".join(
                    [
                        f"<tr>{''.join([f'<td>{cell}</td>' for cell in row])}</tr>"
                        for row in rows
                    ]
                )

                return f"""
                    <div class="mt-3 table-responsive">
                        <table class="table table-hover table-striped" id="operations-table">
                            <thead class="table-dark">
                                <tr>{headers_html}</tr>
                            </thead>
                            <tbody>{rows_html}</tbody>
                        </table>
                    </div>
                """
        except Exception as e:
            print(f"Table extraction error: {e}")

    return None


def extract_insights_viz_data(data, query, tool):
    """Extract visualization data from MCP response data"""
    if not data.get("rows") or len(data["rows"]) == 0:
        return None

    import pandas as pd

    df = pd.DataFrame(data["rows"])
    viz_data = {}

    # Car data specific visualizations
    if "CarData" in tool and "Selling_Price" in df.columns:
        # Top 10 cars by price
        if "Car_Name" in df.columns:
            top_cars = df.nlargest(10, "Selling_Price")
            viz_data["topCarPrices"] = top_cars.set_index("Car_Name")[
                "Selling_Price"
            ].to_dict()

        # Fuel type distribution (if available)
        if "Fuel_Type" in df.columns:
            fuel_counts = df["Fuel_Type"].value_counts().head(5)
            viz_data["fuelTypeDistribution"] = fuel_counts.to_dict()

        # Year distribution
        if "Year" in df.columns:
            df["Year_Only"] = pd.to_datetime(df["Year"]).dt.year
            year_counts = df["Year_Only"].value_counts().head(8).sort_index()
            viz_data["yearDistribution"] = year_counts.to_dict()

    # Sales data visualizations
    elif "Sales" in tool:
        if "TotalAmount" in df.columns and "CustomerID" in df.columns:
            top_customers = df.groupby("CustomerID")["TotalAmount"].sum().nlargest(10)
            viz_data["topCustomerSales"] = top_customers.to_dict()

        if "SaleDate" in df.columns and "TotalAmount" in df.columns:
            df["SaleDate"] = pd.to_datetime(df["SaleDate"])
            monthly_sales = df.groupby(df["SaleDate"].dt.to_period("M"))[
                "TotalAmount"
            ].sum()
            viz_data["monthlySales"] = {
                str(k): v for k, v in monthly_sales.to_dict().items()
            }

    # Customer data visualizations
    elif "Customer" in tool:
        if "JoinDate" in df.columns:
            df["JoinDate"] = pd.to_datetime(df["JoinDate"])
            monthly_joins = df.groupby(df["JoinDate"].dt.to_period("M")).size()
            viz_data["customerGrowth"] = {
                str(k): v for k, v in monthly_joins.to_dict().items()
            }

    # Product data visualizations
    elif "Product" in tool:
        if "Category" in df.columns:
            category_counts = df["Category"].value_counts().head(8)
            viz_data["productCategories"] = category_counts.to_dict()

        if "Price" in df.columns and "ProductName" in df.columns:
            top_priced = df.nlargest(10, "Price")
            viz_data["topProductPrices"] = top_priced.set_index("ProductName")[
                "Price"
            ].to_dict()

    # Feedback data visualizations
    elif "Feedback" in tool:
        if "Score" in df.columns:
            score_dist = df["Score"].value_counts()
            viz_data["feedbackScores"] = score_dist.to_dict()

    # Generic numeric column visualization
    else:
        # Find numeric columns for generic visualization
        numeric_cols = df.select_dtypes(include=["number"]).columns
        if len(numeric_cols) > 0:
            first_numeric = numeric_cols[0]
            if len(df) <= 20:  # Small dataset
                if len(df.columns) > 1:
                    label_col = (
                        df.columns[0]
                        if df.columns[0] != first_numeric
                        else df.columns[1]
                    )
                    viz_data["genericData"] = (
                        df.head(10).set_index(label_col)[first_numeric].to_dict()
                    )
            else:  # Larger dataset - show aggregation
                viz_data["dataOverview"] = {
                    "Total Records": len(df),
                    "Numeric Columns": len(numeric_cols),
                    "Text Columns": len(df.columns) - len(numeric_cols),
                }

    return viz_data if viz_data else None


# Keep only the real data extraction function - remove the fallback functions
def extract_viz_data_from_response(response_text, query):
    """Extract ONLY real numerical data from the response - no fallbacks"""
    import re

    viz_data = {}

    # Extract different types of data based on patterns in your actual files
    patterns = {
        # Project costs with names: "Project Alpha: $150,000"
        "project_costs": r"(?:project|initiative)\s+([^:\n]+):\s*\$?([\d,]+\.?\d*)",
        # Budget categories: "Personnel: $45,000"
        "budget_items": r"([A-Za-z\s]+(?:budget|cost|expense|personnel|technology|infrastructure|training)?):\s*\$?([\d,]+\.?\d*)",
        # Efficiency scores: "Team A efficiency: 4.2/5"
        "efficiency_scores": r"([^:\n]+)\s+(?:efficiency|score|rating|performance):\s*([\d\.]+)(?:/5)?",
        # Percentages: "Availability: 95.5%"
        "percentages": r"([^:\n]+):\s*([\d\.]+)%",
        # Time periods: "Q1 2024: $100,000"
        "temporal_data": r"(Q[1-4]\s*20\d{2}|20\d{2}[\-\s]Q[1-4]|[A-Z][a-z]+\s*20\d{2}):\s*\$?([\d,]+\.?\d*)",
    }

    for pattern_name, pattern in patterns.items():
        matches = re.findall(pattern, response_text, re.IGNORECASE)
        if matches:
            processed_data = {}
            for match in matches:
                try:
                    if len(match) >= 2:
                        name = match[0].strip()
                        value_str = match[1].replace(",", "")
                        if (
                            value_str and name and len(name) > 2
                        ):  # More strict filtering
                            value = float(value_str)
                            if value > 0:
                                processed_data[name] = value
                except (ValueError, IndexError):
                    continue

            # Only include if we have at least 2 meaningful data points
            if processed_data and len(processed_data) >= 2:
                viz_data[pattern_name] = processed_data
                print(f"Found {pattern_name}: {processed_data}")

    return viz_data if viz_data else None


def _response_contains_numerical_data(response_text):
    """Check if response contains numerical data worth visualizing"""
    import re

    patterns = [
        r"\$[\d,]+",  # Dollar amounts
        r"\d+%",  # Percentages
        r"\d+\.\d+",  # Decimal numbers
        r":\s*\d+",  # Colon followed by numbers
        r"\d+\s*(hours|days|weeks|months)",  # Time periods
        r"\d+\s*(employees|projects|incidents)",  # Counts
    ]

    count = 0
    for pattern in patterns:
        matches = re.findall(pattern, response_text)
        count += len(matches)
        if count >= 2:
            print(f"Found numerical data: {matches[:3]}...")
            return True

    print(f"Found {count} numerical patterns (need 2+)")
    return False


def clean_response_text(text):
    """Remove JavaScript code and function definitions from response"""
    import re

    # Remove function definitions
    text = re.sub(r"function\s+\w+\s*\([^)]*\)\s*\{[\s\S]*?\}", "", text)
    # Remove variable assignments with functions
    text = re.sub(r"(const|let|var)\s+\w+\s*=\s*function[\s\S]*?\};?", "", text)
    # Remove object method definitions
    text = re.sub(r"\w+\s*:\s*function\s*\([^)]*\)\s*\{[\s\S]*?\}", "", text)
    # Remove DOM manipulation
    text = re.sub(r"document\.createElement[\s\S]*?;", "", text)
    text = re.sub(r"\w+\.innerHTML\s*=[\s\S]*?;", "", text)
    text = re.sub(r"\w+\.appendChild[\s\S]*?;", "", text)
    # Remove chart creation calls
    text = re.sub(r"createChart\([^)]*\);?", "", text)
    # Remove visualization titles that appear as text
    text = re.sub(r"Budget Analysis|Efficiency Scores|Availability Rates", "", text)
    # Clean up extra whitespace
    text = re.sub(r"\s+", " ", text).strip()

    return text





# Add endpoint to view session context
@app.route("/session_context", methods=["GET"])
@login_required
def view_session_context():
    global document_processor

    if document_processor is None:
        return jsonify({"status": "No active session"})

    return jsonify(
        {
            "session_active": True,
            "files_mentioned": len(
                document_processor.session_context["files_mentioned"]
            ),
            "topics_discussed": document_processor.session_context["topics_discussed"],
            "session_summary": document_processor.session_context["session_summary"],
            "conversation_length": len(document_processor.conversation_history),
        }
    )


# Add a simple cache inspection endpoint
@app.route("/inspect_cache")
@login_required
def inspect_cache():
    cache_info = {
        "cache_size": len(file_content_cache),
        "cached_file_ids": list(file_content_cache.keys()),
    }
    return jsonify(cache_info)


# Enhanced cache clearing and debugging endpoints
@app.route("/clear_cache", methods=["POST"])
@login_required
def clear_cache():
    global file_content_cache, folder_structure_cache
    file_content_cache = {}
    folder_structure_cache = {}
    return jsonify({"status": "All caches cleared"})


@app.route("/cache_status")
@login_required
def cache_status():
    return jsonify(
        {
            "cached_files": len(file_content_cache),
            "cached_folders": len(folder_structure_cache),
            "cache_keys": list(file_content_cache.keys())[
                :10
            ],  # First 10 for debugging
        }
    )


@app.route("/modules/<dept>")
@login_required
def modules(dept):
    icons = {
        "ftb": "ftb.jpeg",
        "dmv": "dmv.jpeg",
        "sanjose": "sanjose.jpeg",
        "edd": "edd.jpeg",
        "fiscal": "fiscal.jpeg",
        "ranchocordova": "ranchocordova.jpeg",
        "calpers": "calpers.jpeg",
        "cdfa": "cdfa.jpeg",
        "energy": "energy.jpeg",
    }

    display_names = {
        "ftb": "Franchise Tax Board (FTB)",
        "dmv": "Dept of Motor Vehicles",
        "sanjose": "City of San Jose",
        "edd": "Employment Development Dept",
        "fiscal": "Fi$cal",
        "ranchocordova": "Rancho Cordova",
        "calpers": "CalPERS",
        "cdfa": "CDFA",
        "energy": "Office of Energy Infrastructure",
    }

    modules_list = [
        {"name": "Agent Catalog", "icon": "qa.png", "route": "qa_page"},
        {"name": "Workflow", "icon": "workflow.png", "route": "oops"},
        {"name": "Transaction", "icon": "transaction.png", "route": "oops"},
        {"name": "Insights", "icon": "insights.png", "route": "https://mcp-mainui.streamlit.app/"},
        {"name": "Data Management", "icon": "datamanagement.png", "route": "oops"},
        {"name": "Voice Agent", "icon": "voiceagent.png", "route": "voice_agent"},
    ]

    company_icon = icons.get(dept, "default.jpeg")
    company_name = display_names.get(dept, "Department")

    return render_template(
        "modules.html",
        company_icon=company_icon,
        company_name=company_name,
        modules=modules_list,
    )


@app.route("/voice_agent")
@login_required
def voice_agent():
    """Voice Agent Page"""
    return render_template("voice_agent.html")


@app.route("/debug_routes", methods=["GET"])
def debug_routes():
    """Show all available routes"""
    routes = []
    for rule in app.url_map.iter_rules():
        routes.append(f"{rule.endpoint}: {rule.rule} [{', '.join(rule.methods)}]")
    return "<br>".join(sorted(routes))


if __name__ == "__main__":
    app.run(debug=False, host="0.0.0.0", port=5000)
