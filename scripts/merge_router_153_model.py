"""把 adapter_s14c 合并进基座，产物 C:\\ai\\merged_s14c（D153）。"""
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer
from peft import PeftModel

BASE = r"C:\ai\models\MiniCPM5-2B"
ADAPTER = r"C:\ai\adapter_s14c"
OUT = r"C:\ai\merged_s14c"

base = AutoModelForCausalLM.from_pretrained(
    BASE, dtype=torch.bfloat16, low_cpu_mem_usage=True, use_kernels=False)
model = PeftModel.from_pretrained(base, ADAPTER).merge_and_unload()
model.save_pretrained(OUT, safe_serialization=True)
AutoTokenizer.from_pretrained(BASE).save_pretrained(OUT)
print("merged ok ->", OUT)
