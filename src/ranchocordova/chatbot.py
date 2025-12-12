import os
import re

import numpy as np
import pandas as pd
from sentence_transformers import SentenceTransformer
from transformers import AutoModelForCausalLM, AutoTokenizer, pipeline

# Globals
_llm = None
_embedder = None
_chunks = None
_chunk_embeddings = None
_energy_df = None
_cs_df = None
_dept_df = None

# -------------- FILE SUMMARY -------------------
# this file contains 4 functions:
# initialize_models()- initialize the QWEN2.5-0.5B-INSTRUCT model and its tokenizer. setting the embedding generating model as
# retrieve() - retrieve the most similar chunks from the chunk KB
# extract_rows_from_chunks() - extract the rows from the chunks that match the user's query.
# generate_answer() - passes the user query, retrieved information and chunks to the LLM and generates an answer.

# -------------- WORKFLOW -------------------
# The workflow defined in this file is as follows:
# 1. Initialize the QWEN2.5-0.5B-INSTRUCT model and its tokenizer.
# 2. Set the embedding generating model as SentenceTransformer("all-MiniLM-L6-v2").
# 3. Load the dataframes for energy, customer service, and department information.
# 4. Build the chunk KB from all the dataframes.
# 5. Wait for the user input.
# 6. Once we receive the user input, we will transform the query into the embedding space.
# 7. Then the cosine similarity is used to find the most similar chunks.
# 8. Extract the rows from the chunks that match the user's query.
# 9. Finally LLM generates an answer based on the extracted information, chunks, and sends it back to the user.


def initialize_models():
    """Load LLM, embedder, KB and dataframes once."""
    global _llm, _embedder, _chunks, _chunk_embeddings
    global _energy_df, _cs_df, _dept_df

    if _llm is not None:
        return

    MODEL_NAME = "Qwen/Qwen2.5-0.5B-Instruct"

    print("Loading Rancho Cordova models...")

    tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)
    model = AutoModelForCausalLM.from_pretrained(MODEL_NAME, torch_dtype="auto")
    _llm = pipeline(
        "text-generation",
        model=model,
        tokenizer=tokenizer,
        max_new_tokens=280,
        temperature=0.15,
    )

    _embedder = SentenceTransformer("all-MiniLM-L6-v2")

    base_path = os.path.join(os.path.dirname(__file__), "data")
    _energy_df = pd.read_csv(os.path.join(base_path, "Energy.txt"))
    _cs_df = pd.read_csv(os.path.join(base_path, "CustomerService.txt"))
    _dept_df = pd.read_csv(
        os.path.join(base_path, "Department-city of Rancho Cordova.txt")
    )

    # Build chunk KB
    kb_text = (
        "\n=== ENERGY DATA ===\n"
        + _energy_df.to_string(index=False)
        + "\n\n=== CUSTOMER SERVICE LOGS ===\n"
        + _cs_df.to_string(index=False)
        + "\n\n=== CITY DEPARTMENTS ===\n"
        + _dept_df.to_string(index=False)
    )

    _chunks = []

    # ENERGY TABLE
    for _, row in _energy_df.iterrows():
        _chunks.append(
            f"ENERGY_RECORD | "
            f"CustomerID={row['CustomerID']} | "
            f"AccountType={row['AccountType']} | "
            f"Month={row['Month']} | "
            f"EnergyConsumption_kWh={row['EnergyConsumption_kWh']}"
        )

    # CUSTOMER SERVICE
    for _, row in _cs_df.iterrows():
        text_row = " | ".join([f"{col}={row[col]}" for col in _cs_df.columns])
        _chunks.append(f"CS_RECORD | {text_row}")

    # DEPARTMENTS
    for _, row in _dept_df.iterrows():
        text_row = " | ".join([f"{col}={row[col]}" for col in _dept_df.columns])
        _chunks.append(f"DEPT_RECORD | {text_row}")

    _chunk_embeddings = _embedder.encode(_chunks, convert_to_numpy=True)

    print("✅ Rancho models initialized.")


def retrieve(query, top_k=12):
    # calls the initialize_models() and extract_rows_from_chunks()
    global _embedder, _chunks, _chunk_embeddings

    if _embedder is None:
        initialize_models()

    # transform the user query into a vector representation using the same embedding model
    q_emb = _embedder.encode([query], convert_to_numpy=True)[0]

    # cosine similarity of two vectors is calculated by taking their dot product and dividing by the product of their norms
    # same principle applies to the query vector and each chunk vector
    scores = (
        _chunk_embeddings
        @ q_emb
        / (np.linalg.norm(_chunk_embeddings, axis=1) * np.linalg.norm(q_emb))
    )

    # you can set the top_k values to retrieve the most relevant chunks.
    # you can change it in the function parameters for your experimentation
    top_idx = np.argsort(scores)[::-1][:top_k]

    # Return ONLY non-empty meaningful lines
    retrieved_lines = [
        line for i, line in enumerate(_chunks) if i in top_idx and line.strip()
    ]

    return "\n".join(retrieved_lines)


def extract_rows_from_chunks(query, chunks):
    global _energy_df, _cs_df, _dept_df

    joined = "\n".join(chunks)

    # HEADER DETECTION (domain-agnostic)
    if all(col in joined for col in ["CustomerID", "EnergyConsumption_kWh"]):
        df = _energy_df

    elif all(col in joined for col in ["TicketID", "ServiceType"]):
        df = _cs_df

    elif all(col in joined for col in ["Department", "Manager"]):
        df = _dept_df

    else:
        return None

    # Optional filtering: detect values in chunks --defined to extract values from the energy df
    # for example: CustomerID RC1087
    m = re.search(r"RC\d{4}", joined)
    if m and "CustomerID" in df.columns:
        df = df[df["CustomerID"] == m.group(0)]

    return df.to_dict(orient="records")


SYSTEM_PROMPT = """
You are the official chatbot for the City of Rancho Cordova.

You answer questions ONLY using the information found in the city logs below.
However, you MAY provide light interpretation, summaries, or clarifications—
as long as they are clearly grounded in the logs.

Very important rules:
- You MUST reference the city records directly in your answer.
- You MAY combine or summarize related log entries.
- You MAY generalize slightly if it helps clarity.
- DO NOT invent specific policies, numeric data, or programs that are not in the logs.
- If the logs do not contain the answer, say:
  “I don’t have that information in the city records.”

Your tone: concise, helpful, professional.
"""


def generate_answer(query):
    # calls the initialize_models() and retrieve()
    # RETURNS THE FINAL RESPONSE!!
    global _llm

    if _llm is None:
        initialize_models()

    retrieved = retrieve(query)

    prompt = f"""
<SYSTEM>
{SYSTEM_PROMPT}
</SYSTEM>

<CONTEXT>
{retrieved}
</CONTEXT>

<USER>
{query}
</USER>

<ASSISTANT>
"""

    output = _llm(prompt)[0]["generated_text"]
    answer = output.split("<ASSISTANT>")[-1].strip()

    # Always return a dict so Flask route doesn't break
    return {"answer": answer, "retrieved_text": retrieved}
