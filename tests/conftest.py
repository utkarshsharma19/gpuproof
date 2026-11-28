import os
os.environ["GPUPROOF_NO_DOTENV"] = "1"
os.environ.pop("MODEL_API_KEY", None)
os.environ["GPUPROOF_SCHEDULER"] = "0"
