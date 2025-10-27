from PerSymRAG import PerSymRAG, insert_dataset, retrieval_dataset, query_dataset
import asyncio
from llm import DATASET_NAME
dataset_name = 'VisRAG-Ret-Test-InfoVQA'    #The dataset name
                                            #The dataset should put at 'PerSym-RAG/openbmb/testdata/{testdata}'
                                            #The dataset come from 'https://huggingface.co/openbmb/datasets'
DATASET_NAME = dataset_name
model_name_or_path = ''                     #VLM embedding model
kg = PerSymRAG(dataset_name,model_name_or_path)

#Knowledge Graph Construction
asyncio.run(insert_dataset(dataset_name,kg))

#Retrieval Experimental
asyncio.run(retrieval_dataset(dataset_name, kg, 0.4 , 10))

#Generation Experimental
asyncio.run(query_dataset(dataset_name, kg, phi=0.4, topk=1))
