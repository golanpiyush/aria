import httpx
import asyncio
import os

# Your Ollama settings from personality.py
ARIA_MODEL = "llama3.1:8b-instruct-q4_K_M"  # Match what's in your personality.py
OLLAMA_HOST = "http://localhost:11434"  # Match what's in your personality.py

async def diagnose_ollama():
    print("🔍 Diagnosing Ollama connection...")
    print(f"Model: {ARIA_MODEL}")
    print(f"Host: {OLLAMA_HOST}")
    print("-" * 50)
    
    # Test 1: Basic connection
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.get(f"{OLLAMA_HOST}/api/tags")
            print(f"✅ Test 1: Connected to Ollama")
            print(f"   Status: {r.status_code}")
            print(f"   Response: {r.text[:200]}")
    except Exception as e:
        print(f"❌ Test 1: Failed to connect - {e}")
        return
    
    # Test 2: Check if model exists
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.post(
                f"{OLLAMA_HOST}/api/show",
                json={"name": ARIA_MODEL}
            )
            if r.status_code == 200:
                print(f"✅ Test 2: Model '{ARIA_MODEL}' exists")
                model_info = r.json()
                print(f"   Model details: {model_info.get('modelfile', '')[:100]}...")
            else:
                print(f"❌ Test 2: Model '{ARIA_MODEL}' not found")
                print(f"   Status: {r.status_code}")
                print(f"   Response: {r.text}")
    except Exception as e:
        print(f"❌ Test 2: Model check failed - {e}")
    
    # Test 3: List available models
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.get(f"{OLLAMA_HOST}/api/tags")
            if r.status_code == 200:
                models = r.json().get('models', [])
                print(f"✅ Test 3: Available models ({len(models)}):")
                for m in models[:5]:  # Show first 5
                    print(f"   - {m.get('name')}")
    except Exception as e:
        print(f"❌ Test 3: Failed to list models - {e}")

asyncio.run(diagnose_ollama())