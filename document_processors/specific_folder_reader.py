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
        # You'll need to find your actual project management folder ID from Google Drive
        self.project_folder_id = "1_RuIezT1KN8miQ_3_167rkCXP9ZoZq35"

    def _search_files(self, args):
        """Override to search with project-specific terms"""
        query = args.get("query", "")
        max_results = args.get("max_results", 20)

        # Try project-specific search terms
        project_queries = []
        if query:
            project_queries = [
                f"{query} project",
                f"{query} management",
                f"project {query}",
                query,  # Original query as fallback
            ]
        else:
            project_queries = ["project", "plan", "milestone", "timeline"]

        all_files = []
        seen_ids = set()

        for search_query in project_queries:
            response = requests.post(
                f"{self.http_server_url}/call_tool",
                json={
                    "name": "search_gdrive_files",
                    "arguments": {"query": search_query, "max_results": max_results},
                },
            )

            if response.status_code == 200:
                result = response.json()
                if result.get("success"):
                    files_found = result.get("data", [])
                    # Filter for project-related files and avoid duplicates
                    for f in files_found:
                        if f["id"] not in seen_ids:
                            file_name_lower = f.get("name", "").lower()
                            # Check if file is project-related
                            if any(
                                keyword in file_name_lower
                                for keyword in [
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
                                seen_ids.add(f["id"])

            # Stop if we have enough files
            if len(all_files) >= max_results:
                break

        return {
            "success": True,
            "files": [
                {
                    "id": f["id"],
                    "name": f["name"],
                    "type": f.get("mimeType", "unknown"),
                    "size": f.get("size", "unknown"),
                    "modified": f.get("modifiedTime", "unknown"),
                }
                for f in all_files[:max_results]
            ],
            "total_found": len(all_files),
            "search_location": "project_management_files",
        }




# Operations-specific document processor class
class OperationsDocumentProcessor(ClaudeLikeDocumentProcessor):
    def __init__(self, http_server_url, claude_client):
        super().__init__(http_server_url, claude_client)
        self.operations_folder_id = "116wKTVLaOkK6QRyozG6cx9SBloxUWTro"

    def _initialize_document_awareness(self):
        """Override to use tax-specific document discovery"""
        print("📁 Initializing tax document discovery...")

        # Use the enhanced discovery terms that include tax forms
        discovery_terms = {
            "form_100": [
                "form 100",
                "corporate tax",
                "corporation",
                "corporate income",
            ],
            "form_540": ["form 540", "individual tax"],
            "form_540es": ["form 540es"],
            "form_568": ["form 568", "llc tax"],
            "form_3522": ["form 3522", "llc annual"],
            "schedule_ca": [
                "schedule ca",
                "california agi",
                "federal agi",
                "adjustments",
            ],
            "tax_data": ["tax", "taxpayer", "income", "agi", "refund", "payment"],
        }

        discovered_files = {}
        total_files_found = 0

        for category, terms in discovery_terms.items():
            print(f"📁 Discovering {category} documents...")
            category_files = self._discover_files_by_category(terms)
            discovered_files[category] = category_files
            total_files_found += len(category_files)
            print(f"   Found {len(category_files)} {category} files")

        # Update session context
        self.session_context["document_catalog"] = discovered_files
        self.session_context["total_documents_available"] = total_files_found

        # Use tax-specific summary
        catalog_summary = self._create_tax_document_summary(discovered_files)
        self.session_context["session_summary"] = catalog_summary

        print(
            f"✅ Tax document discovery complete: {total_files_found} total files cataloged"
        )
        return discovered_files

    def _create_tax_document_summary(self, discovered_files):
        """Create summary focused on tax forms"""
        summary_parts = ["📋 TAX FORMS CATALOG:\n"]

        for category, files in discovered_files.items():
            if files:
                form_name = {
                    "form_100": "Form 100 (Corporate Tax)",
                    "form_540": "Form 540 (Individual Income Tax)",
                    "form_540es": "Form 540ES (Estimated Payments)",
                    "form_568": "Form 568 (LLC Tax)",
                    "form_3522": "Form 3522 (LLC Annual Tax)",
                    "schedule_ca": "Schedule CA (AGI Adjustments)",
                    "tax_data": "General Tax Data",
                }.get(category, category.upper())

                summary_parts.append(f"**{form_name}** ({len(files)} files):")

                top_files = list(files.items())[:3]
                for file_id, file_info in top_files:
                    summary_parts.append(f"  • {file_info['name']}")

                if len(files) > 3:
                    summary_parts.append(f"  ... and {len(files) - 3} more files")
                summary_parts.append("")

        return "\n".join(summary_parts)

    def _search_files(self, args):
        """Search for tax forms and taxpayer data"""
        query = args.get("query", "")
        max_results = args.get("max_results", 20)

        # Tax form specific search terms
        tax_searches = []
        if query:
            tax_searches = [query, f"{query} tax", f"form {query}", f"{query} return"]

        # Add specific tax form searches
        tax_searches.extend(
            [
                "form 100",
                "form 540",
                "form 568",
                "form 3522",
                "schedule ca",
                "corporate tax",
                "individual tax",
                "llc tax",
                "refund",
                "agi",
            ]
        )

        all_files = []
        seen_ids = set()

        for search_query in tax_searches:
            try:
                response = requests.post(
                    f"{self.http_server_url}/call_tool",
                    json={
                        "name": "search_gdrive_files",
                        "arguments": {
                            "query": search_query,
                            "max_results": max_results,
                        },
                    },
                )

                if response.status_code == 200:
                    result = response.json()
                    if result.get("success"):
                        files_found = result.get("data", [])
                        for f in files_found:
                            if f["id"] not in seen_ids:
                                file_name_lower = f.get("name", "").lower()
                                # Look for tax-related files
                                if any(
                                    keyword in file_name_lower
                                    for keyword in [
                                        "form",
                                        "tax",
                                        "100",
                                        "540",
                                        "568",
                                        "3522",
                                        "schedule",
                                        "corporate",
                                        "individual",
                                        "llc",
                                        "refund",
                                        "agi",
                                        "income",
                                    ]
                                ):
                                    all_files.append(f)
                                    seen_ids.add(f["id"])

                if len(all_files) >= max_results:
                    break

            except Exception as e:
                print(f"Tax search error for '{search_query}': {e}")
                continue

        return {
            "success": True,
            "files": [
                {"id": f["id"], "name": f["name"], "type": f.get("mimeType", "unknown")}
                for f in all_files
            ],
            "total_found": len(all_files),
            "search_location": "tax_forms",
        }
