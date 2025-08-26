# agents/feedback_agent.py
import requests

class FeedbackAgent:
    def __init__(self, model_name="llama3", ollama_url="http://localhost:11434"):
        self.model_name = model_name
        self.ollama_url = ollama_url

    def ask_ollama(self, prompt):
        """
        Send a prompt to the local Ollama model and get the generated response.
        """
        try:
            resp = requests.post(
                f"{self.ollama_url}/api/generate",
                json={"model": self.model_name, "prompt": prompt, "stream": False}
            )
            resp.raise_for_status()
            data = resp.json()
            return data.get("response", "").strip()
        except Exception as e:
            return f"[FeedbackAgent Error] {str(e)}"

    def process_feedback(self, extraction_results, user_feedback):
        """
        Take extracted results and user feedback, return an improved version.
        """
        prompt = f"""
        The following is the extracted data from PDF:
        {extraction_results}

        User feedback:
        {user_feedback}

        Please suggest improvements or corrections in a structured format:
        - Fields needing change
        - Corrected values
        - Reason for change
        """
        return self.ask_ollama(prompt)
