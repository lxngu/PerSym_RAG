import torch
from openmatch.modeling.modeling_minicpmv.modeling_minicpmv import LlamaTokenizerWrapper as tokenizer_cls
from openmatch.modeling import DRModelForInference
from openmatch.arguments import ModelArguments,DataArguments
from openmatch.arguments import InferenceArguments as EncodingArguments
from openmatch.dataset import InferenceDataset
import glob
import os
from openmatch.inference import distributed_parallel_embedding_inference
from openmatch.retriever import distributed_parallel_retrieve
import datasets
import csv
import pandas as pd
def load_beir_qrels(qrels_file):
    qrels = {}
    with open(qrels_file) as f:
        tsvreader = csv.DictReader(f, delimiter="\t")
        for row in tsvreader:
            qid = row["query-id"]
            pid = row["corpus-id"]
            rel = int(row["score"])
            if qid in qrels:
                qrels[qid][pid] = rel
            else:
                qrels[qid] = {pid: rel}
    return qrels

def load_dataset(dataset_name,tokenizer):
    work_dir = './../'
    corpus_path = work_dir + f'openbmb/testdata/{dataset_name}/corpus'
    query_path = work_dir + f'openbmb/testdata/{dataset_name}/queries'
    qrels_path = work_dir + f'openbmb/testdata/{dataset_name}/qrels'
    corpus_file = glob.glob(os.path.join(corpus_path, "*.parquet"))
    query_file = glob.glob(os.path.join(query_path, "*.parquet"))
    qrels_file = glob.glob(os.path.join(qrels_path, "*.tsv"))
    print(qrels_file)
    qrels_dataset = load_beir_qrels(qrels_file[0])
    query_template = "<query>"
    data_args = DataArguments(query_path=query_path, corpus_path=corpus_path, query_template=query_template, doc_template="<text>",
                              q_max_len=512, p_max_len=2048, )
    encoding_args = EncodingArguments(use_gpu=True, output_dir=work_dir + 'tmp_data/test01/aaa', per_device_eval_batch_size=1)
    query_dataset = InferenceDataset.load(
        tokenizer=tokenizer,
        data_args=data_args,
        data_files=query_file,
        full_tokenization=False,
        mode="multimodal",
        template=data_args.query_template,
        stream=True,
        batch_size=encoding_args.per_device_eval_batch_size,
        num_processes=encoding_args.world_size,
        process_index=encoding_args.process_index,
        filter_fn=None,
        cache_dir=data_args.data_cache_dir,
        content='queries',
        from_hf_repo=data_args.from_hf_repo
    )
    corpus_dataset = InferenceDataset.load(
        tokenizer=tokenizer,
        data_args=data_args,
        data_files=corpus_file,
        full_tokenization=True,
        mode="multimodal",
        template=data_args.doc_template,
        stream=True,
        batch_size=encoding_args.per_device_eval_batch_size,
        num_processes=encoding_args.world_size,
        process_index=encoding_args.process_index,
        cache_dir=data_args.data_cache_dir,
        filter_fn=None,
        content='corpus',
        from_hf_repo=data_args.from_hf_repo
    )
    return query_dataset, corpus_dataset, qrels_dataset

def load_query_answer(dataset_name):
    work_dir = './../'
    query_path = work_dir + f'openbmb/testdata/{dataset_name}/queries'
    query_file = glob.glob(os.path.join(query_path, "*.parquet"))
    query_df = pd.read_parquet(query_file)
    return query_df
