import re
import json
import time
import requests
from typing import List, Dict, Any
import anthropic
import hashlib
import time
import random
import openai
import os
from enum import Enum
import openai
from document_processors.claude_processor import ClaudeLikeDocumentProcessor


# This is the project documents accessor
class ProjectDocumentProcessor(ClaudeLikeDocumentProcessor):
    def __init__(self, http_server_url, claude_client):
        super().__init__(http_server_url, claude_client)
        self.project_folder_id = "1_RuIezT1KN8miQ_3_167rkCXP9ZoZq35"

    def _search_files(self, args):
        """Override to FORCE folder-scoped search only"""
        query = args.get("query", "")
        max_results = args.get("max_results", 20)

        print(f"  🔍 Project search in folder: '{query}' (max {max_results})")

        try:
            # FORCE folder scope - don't search outside
            response = requests.post(
                f"{self.http_server_url}/call_tool",
                json={
                    "name": "search_gdrive_files",
                    "arguments": {
                        "query": query,
                        "max_results": max_results,
                        "folder_id": self.project_folder_id,  # ALWAYS use folder
                    },
                },
                timeout=10,  # Reduced timeout
            )

            all_files = []
            if response.status_code == 200:
                result = response.json()
                if result.get("success"):
                    files_found = result.get("data", [])

                    # Filter for project-related files
                    for f in files_found:
                        file_name_lower = f.get("name", "").lower()
                        if any(
                            kw in file_name_lower
                            for kw in [
                                "project",
                                "plan",
                                "milestone",
                                "timeline",
                                "budget",
                                "resource",
                                "task",
                                "deliverable",
                                "roadmap",
                            ]
                        ):
                            all_files.append(f)

                    print(f"  ✓ Found {len(all_files)} project files in folder")
                else:
                    print(f"  ⚠️ Search failed: {result.get('error', 'unknown')}")
            else:
                print(f"  ⚠️ HTTP {response.status_code}")

            return {
                "success": len(all_files) > 0,
                "files": [
                    {
                        "id": f["id"],
                        "name": f["name"],
                        "type": f.get("mimeType", "unknown"),
                        "size": f.get("size", "unknown"),
                        "modified": f.get("modifiedTime", "unknown"),
                    }
                    for f in all_files
                ],
                "total_found": len(all_files),
                "search_location": f"project_folder_{self.project_folder_id}",
            }

        except requests.Timeout:
            print("  ⏱️ Project search timed out")
            return {"success": False, "files": [], "total_found": 0}
        except Exception as e:
            print(f"  ❌ Project search error: {e}")
            return {"success": False, "files": [], "total_found": 0}

    def _initialize_document_awareness(self):
        """Project discovery with STRICT folder scoping"""

        if self._discovery_complete:
            print("📦 Project discovery already complete")
            return self.session_context.get("document_catalog", {})

        if self._discovery_lock:
            print("⏳ Project discovery in progress...")
            max_wait = 10
            waited = 0
            while self._discovery_lock and waited < max_wait:
                time.sleep(0.5)
                waited += 0.5
            return self.session_context.get("document_catalog", {})

        self._discovery_lock = True

        try:
            print(f"🔍 Project discovery in folder: {self.project_folder_id}")

            # Search ONLY in this folder
            result = self._search_files({"query": "project", "max_results": 50})

            if not result.get("success") or not result.get("files"):
                print("⚠️ No project files found in folder")
                discovered_files = {"projects": {}}
            else:
                discovered_files = self._categorize_project_files(
                    result.get("files", [])
                )

            total_files_found = sum(len(files) for files in discovered_files.values())

            self.session_context["document_catalog"] = discovered_files
            self.session_context["total_documents_available"] = total_files_found
            self.session_context["discovery_timestamp"] = time.time()

            print(f"✅ Project discovery: {total_files_found} files in folder")

            self._discovery_complete = True

            return discovered_files

        finally:
            self._discovery_lock = False

    def _categorize_project_files(self, files):
        """Fast categorization for project files"""
        categories = {"projects": [], "budgets": [], "timelines": [], "resources": []}

        for file in files:
            name = file.get("name", "").lower()

            if "budget" in name or "cost" in name:
                categories["budgets"].append(file)
            elif "timeline" in name or "schedule" in name:
                categories["timelines"].append(file)
            elif "resource" in name or "team" in name:
                categories["resources"].append(file)
            else:
                categories["projects"].append(file)

        result = {}
        for cat, file_list in categories.items():
            if file_list:
                result[cat] = {
                    f["id"]: {
                        "name": f["name"],
                        "type": f.get("mimeType", "unknown"),
                        "relevance_score": 10,
                    }
                    for f in file_list
                }

        return result


# Operations-specific document processor class
class OperationsDocumentProcessor(ClaudeLikeDocumentProcessor):
    def __init__(self, http_server_url, claude_client):
        super().__init__(http_server_url, claude_client)
        # KEEP the folder ID - it's useful for scoped searches
        self.operations_folder_id = "116wKTVLaOkK6QRyozG6cx9SBloxUWTro"

    def _initialize_document_awareness(self):
        """Tax-specific discovery with lock to prevent duplicates"""

        # CHECK IF ALREADY DONE (prevents repeated calls)
        if self._discovery_complete:
            print("📦 Tax discovery already complete")
            return self.session_context.get("document_catalog", {})

        # CHECK IF CURRENTLY RUNNING (prevents parallel calls)
        if self._discovery_lock:
            print("⏳ Tax discovery in progress, waiting...")
            max_wait = 30
            waited = 0
            while self._discovery_lock and waited < max_wait:
                time.sleep(0.5)
                waited += 0.5
            return self.session_context.get("document_catalog", {})

        # SET LOCK
        self._discovery_lock = True

        try:
            print("🔍 Initializing tax document discovery...")

            # SINGLE targeted search instead of multiple
            search_args = {
                "query": "tax",  # Specific search term, NOT empty string
                "max_results": 50,
            }

            # Use folder scope if available
            if self.operations_folder_id:
                search_args["folder_id"] = self.operations_folder_id

            result = self.execute_tool("search_files", search_args)

            if not result.get("success") or not result.get("files"):
                print("⚠️ Tax search returned no files")
                discovered_files = {"tax_forms": {}}
            else:
                # Categorize the files we found
                discovered_files = self._categorize_tax_files(result.get("files", []))

            total_files_found = sum(len(files) for files in discovered_files.values())

            # Cache results
            self.session_context["document_catalog"] = discovered_files
            self.session_context["total_documents_available"] = total_files_found
            self.session_context["discovery_timestamp"] = time.time()

            # Create summary
            catalog_summary = self._create_tax_document_summary(discovered_files)
            self.session_context["session_summary"] = catalog_summary

            print(f"✅ Tax discovery complete: {total_files_found} files")

            # MARK AS COMPLETE
            self._discovery_complete = True

            return discovered_files

        except Exception as e:
            print(f"❌ Tax discovery error: {e}")
            import traceback

            traceback.print_exc()
            return {}
        finally:
            # ALWAYS RELEASE LOCK
            self._discovery_lock = False

    def _create_tax_document_summary(self, discovered_files):
        """Create summary for tax documents"""
        summary_parts = ["📊 TAX DOCUMENT CATALOG:\n"]

        for category, files in discovered_files.items():
            if files:
                cat_name = {
                    "form_100": "Corporate Tax (Form 100)",
                    "form_540": "Individual Tax (Form 540)",
                    "form_568": "LLC Tax (Form 568)",
                    "schedules": "Tax Schedules",
                    "general_tax": "General Tax Documents",
                }.get(category, category.upper())

                summary_parts.append(f"**{cat_name}** ({len(files)} files):")

                top_files = list(files.items())[:3]
                for file_id, file_info in top_files:
                    summary_parts.append(f"  • {file_info['name']}")

                if len(files) > 3:
                    summary_parts.append(f"  ... and {len(files) - 3} more files")
                summary_parts.append("")

        return "\n".join(summary_parts)

    def _categorize_tax_files(self, files):
        """Fast pattern-based categorization for tax files"""
        categories = {
            "form_100": [],
            "form_540": [],
            "form_568": [],
            "schedules": [],
            "general_tax": [],
        }

        for file in files:
            name = file.get("name", "").lower()

            if "100" in name or "corporate" in name:
                categories["form_100"].append(file)
            elif "540" in name or "individual" in name:
                categories["form_540"].append(file)
            elif "568" in name or "3522" in name or "llc" in name:
                categories["form_568"].append(file)
            elif "schedule" in name:
                categories["schedules"].append(file)
            else:
                categories["general_tax"].append(file)

        # Convert to expected format
        result = {}
        for cat, file_list in categories.items():
            if file_list:
                result[cat] = {
                    f["id"]: {
                        "name": f["name"],
                        "type": f.get("mimeType", "unknown"),
                        "relevance_score": 10,
                    }
                    for f in file_list
                }

        return result

    def _discover_tax_documents_dynamically(self):
        """Discover with folder scoping if available"""
        # Build search arguments
        search_args = {"query": "tax", "max_results": 100}

        # Add folder ID to scope search if available (OPTIONAL)
        if hasattr(self, "operations_folder_id") and self.operations_folder_id:
            search_args["folder_id"] = self.operations_folder_id

        result = self.execute_tool("search_files", search_args)

        if not result.get("success"):
            return {}

        # Auto-categorize by pattern matching
        files = result.get("files", [])
        categories = {
            "corporate_tax": [],
            "individual_tax": [],
            "llc_tax": [],
            "schedules": [],
            "general_tax": [],
        }

        for file in files:
            name = file.get("name", "").lower()

            # Pattern matching (dynamic, not hardcoded)
            if re.search(r"form\s*100|corporate", name):
                categories["corporate_tax"].append(file)
            elif re.search(r"form\s*540|individual", name):
                categories["individual_tax"].append(file)
            elif re.search(r"form\s*568|form\s*3522|llc", name):
                categories["llc_tax"].append(file)
            elif re.search(r"schedule", name):
                categories["schedules"].append(file)
            else:
                categories["general_tax"].append(file)

        # Convert to expected format
        discovered = {}
        for category, file_list in categories.items():
            if file_list:
                discovered[category] = {
                    f["id"]: {
                        "name": f["name"],
                        "type": f.get("mimeType", "unknown"),
                        "relevance_score": 10,
                    }
                    for f in file_list
                }

        return discovered

    def _search_files(self, args):
        """Search with folder scoping - USING BATCH SEARCH"""
        query = args.get("query", "")
        max_results = args.get("max_results", 20)

        # Build tax-specific search variations
        tax_queries = []
        if query:
            tax_queries = [query, f"{query} tax", f"form {query}"]
        else:
            tax_queries = ["form 540", "form 100", "schedule ca", "tax"]

        # Limit to 5 queries
        tax_queries = tax_queries[:5]

        # USE BATCH SEARCH with optional folder scoping
        all_files = []
        seen_ids = set()

        # If folder ID exists, scope the searches
        if hasattr(self, "operations_folder_id") and self.operations_folder_id:
            # Sequential but folder-scoped (faster because smaller search space)
            for search_query in tax_queries:
                try:
                    response = requests.post(
                        f"{self.http_server_url}/call_tool",
                        json={
                            "name": "search_gdrive_files",
                            "arguments": {
                                "query": search_query,
                                "max_results": max_results,
                                "folder_id": self.operations_folder_id,  # SCOPE TO FOLDER
                            },
                        },
                        timeout=5,
                    )

                    if response.status_code == 200:
                        result = response.json()
                        if result.get("success"):
                            for f in result.get("data", []):
                                if f["id"] not in seen_ids:
                                    all_files.append(f)
                                    seen_ids.add(f["id"])

                    if len(all_files) >= max_results:
                        break

                except Exception as e:
                    print(f"Search error: {e}")
                    continue
        else:
            # No folder ID - use parallel batch search
            all_files = self._batch_search_files(tax_queries, max_results)

        return {
            "success": True,
            "files": [
                {"id": f["id"], "name": f["name"], "type": f.get("mimeType", "unknown")}
                for f in all_files[:max_results]
            ],
            "total_found": len(all_files),
            "search_location": "operations_folder"
            if hasattr(self, "operations_folder_id")
            else "global_search",
        }
