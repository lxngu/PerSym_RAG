import asyncio
from uuid import uuid4
from openmatch.modeling import DRModelForInference
from openmatch.arguments import ModelArguments
from openmatch.modeling.modeling_minicpmv.modeling_minicpmv import LlamaTokenizerWrapper as tokenizer_cls
import llm
from prompt import *
import re
from hashlib import md5
from collections import  defaultdict
import numpy as np
import torch
import os
import base64
import torch.nn.functional as F
from nano_vectordb import NanoVectorDB
from PIL import Image
import datasets
import loaddata
import json
from io import BytesIO
import jsonlines
import math
from storage import DataStorage
import time
# from storage import JsonKVStorage,NanoVectorDBStorage,NetworkXStorage
def weighted_mean_pooling(hidden, attention_mask):
    attention_mask_ = attention_mask * attention_mask.cumsum(dim=1)
    s = torch.sum(hidden * attention_mask_.unsqueeze(-1).float(), dim=1)
    d = attention_mask_.sum(dim=1, keepdim=True).float()
    reps = s / d
    return reps

def compute_mdhash_id(content, prefix: str = ""):
    return prefix + md5(content.encode()).hexdigest()
def packet_data(id,tokenizer, text='', image=None):
    return {'id': [id], 'text': [text], 'image': [image], 'tokenizer': tokenizer}
def union_packets(packets):
    union_packets = {'id': [], 'text': [], 'image': []}
    for packet in packets:
        union_packets['id'].extend(packet['id'])
        union_packets['text'].extend(packet['text'])
        union_packets['image'].extend(packet['image'])
    return union_packets

def encode_image(image_path):
    Image.MAX_IMAGE_PIXELS = None
    with open(image_path, "rb") as image_file:
        image_data = image_file.read()
    # print(len(image_data))
    image = Image.open(BytesIO(image_data))
    size = image.width*image.height
    while size >= 178956970:
        image = image.resize((image.width//2, image.height//2),  Image.Resampling.LANCZOS)
        size = image.width * image.height
        image.save(image_path)
        with open(image_path, "rb") as image_file:
            image_data = image_file.read()
    return base64.b64encode(image_data).decode('utf-8')
def encode_PIL_image(image):
    # image.show()
    buffer = BytesIO()
    image.save(buffer, format="JPEG")
    buffer.seek(0)
    return base64.b64encode(buffer.read()).decode('utf-8')

def split_string_by_multi_markers(content: str, markers: list[str]) -> list[str]:
    """Split a string by multiple markers"""
    if not markers:
        return [content]
    results = re.split("|".join(re.escape(marker) for marker in markers), content)
    return [r.strip() for r in results if r.strip()]
def combin_string_with_multi_markers(content: list[str], markers: list[str]) -> str:
    if not markers:
        return '|'.join(content)
    results = ("|".join(re.escape(markers) for markers in markers)).join(content)
    return results

def read_jsonl(path):
    results = {}
    if os.path.exists(path):
        with open(path, 'r') as f:
            for line in f.readlines():
                the_json = json.loads(line.strip())
                if isinstance(the_json['id'], list):
                    results[tuple(the_json['id'])] = the_json
                else:
                    results[the_json['id']] = the_json
    return results

def save_jsonl(path,data):
    with open(path, 'w') as f:
        for k,d in data.items():
            f.write(json.dumps(d) + '\n')

def locate_json_string_body_from_string(content: str):
    """Locate the JSON string body from a string"""
    maybe_json_str = re.search(r"{.*}", content, re.DOTALL)
    if maybe_json_str is not None:
        return maybe_json_str.group(0)
    else:
        return None

async def query_process(query):
    kw_prompt_temp = PROMPTS["keywords_extraction"]
    message = [
        {"role": "system", "content": [
            {
                "type": "text",
                "text": kw_prompt_temp
            },
        ]
         },
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": query
                },
            ]
        }
    ]
    result = await llm.invoke_llm(message)
    # print(result)
    json_text = locate_json_string_body_from_string(result)
    try:
        keywords_data = json.loads(json_text)
        keywords = keywords_data.get("low_level_keywords", [])
        keywords = ", ".join(keywords)
    except json.JSONDecodeError:
        try:
            result = "{" + result.split("{")[1].split("}")[0] + "}"

            keywords_data = json.loads(result)
            keywords = keywords_data.get("low_level_keywords", [])
            keywords.expand(keywords_data.get("high_level_keywords", []))
            keywords = ", ".join(keywords)
        # Handle parsing error
        except json.JSONDecodeError as e:
            print(f"JSON parsing error: {e}")
            return PROMPTS["fail_response"]
    print(keywords)
    if keywords == '':
        print('error here')
    return keywords

def image_split(image):
    width,height = image.size
    new_images = []
    if height>2*width:
        n = math.ceil(height/width)-1
        delta = (height-2*width)/(n-1)
        for i in range(n):
            box = (0,i*delta,width,height-(n-i-1)*delta)
            new_images.append(image.crop(box))
    else:
        new_images = [image]
    # for new_image in new_images:
    #     new_image.show()
    return new_images

def most_similar_embedding(new_dict,pre_dict):
    pre_embeddings = np.array([pre['embedding'] for pre in pre_dict])
    new_embeddings = np.array([new['embedding'] for new in new_dict])
    pre_norm = pre_embeddings / np.linalg.norm(pre_embeddings, axis=1, keepdims=True)
    new_norm = new_embeddings / np.linalg.norm(new_embeddings, axis=1, keepdims=True)

    cosine_similarities = np.dot(new_norm, pre_norm.T)
    most_similar_values = np.max(cosine_similarities, axis=1)
    most_similar_indices = np.argmax(cosine_similarities, axis=1)
    return most_similar_values,most_similar_indices

async def response_judge(query,response,answer):
    prompt = PROMPTS['judge']
    # print(answer)
    content = [{'type':'text', 'text': f'Query: {query}'},
               {'type':'text', 'text': f'Standard Answer: {answer}'},
               {'type':'text', 'text': f'User Response: {response}'}]
    message = [{'role': 'system', 'content': [{'type': 'text', 'text': prompt}]}, {'role': 'user', 'content': content}]
    result = await llm.invoke_llm(message)
    # print(result)
    return result

def preprocess_text(text):
    # 替换换行符和制表符并去除前后空白
    if text == None:
        return text
    text = text.replace('\n', ' ').replace('\t', ' ').strip()

    # 定义标点符号和模式
    punct = [';', r"/", '[', ']', '"', '{', '}', '(', ')', '=', '+', '\\', '_', '-', '>', '<', '@', '`', ',', '?', '!']
    period_strip = re.compile(r"(?!<=\d)(\.)(?!\d)")
    comma_strip = re.compile(r"(\d)(\,)(\d)")

    # 定义缩略词映射
    contractions = {
        "aint": "ain't", "arent": "aren't", "cant": "can't", "couldve": "could've", "couldnt": "couldn't",
        "couldn'tve": "couldn't've", "couldnt've": "couldn't've", "didnt": "didn't", "doesnt": "doesn't",
        "dont": "don't", "hadnt": "hadn't", "hadnt've": "hadn't've", "hadn'tve": "hadn't've", "hasnt": "hasn't",
        "havent": "haven't", "hed": "he'd", "hed've": "he'd've", "he'dve": "he'd've", "hes": "he's", "howd": "how'd",
        "howll": "how'll", "hows": "how's", "Id've": "I'd've", "I'dve": "I'd've", "Im": "I'm", "Ive": "I've",
        "isnt": "isn't", "itd": "it'd", "itd've": "it'd've", "it'dve": "it'd've", "itll": "it'll", "let's": "let's",
        "maam": "ma'am", "mightnt": "mightn't", "mightnt've": "mightn't've", "mightn'tve": "mightn't've", "mightve": "might've",
        "mustnt": "mustn't", "mustve": "must've", "neednt": "needn't", "notve": "not've", "oclock": "o'clock",
        "oughtnt": "oughtn't", "ow's'at": "'ow's'at", "'ows'at": "'ow's'at", "'ow'sat": "'ow's'at", "shant": "shan't",
        "shed've": "she'd've", "she'dve": "she'd've", "she's": "she's", "shouldve": "should've", "shouldnt": "shouldn't",
        "shouldnt've": "shouldn't've", "shouldn'tve": "shouldn't've", "somebody'd": "somebodyd", "somebodyd've": "somebody'd've",
        "somebody'dve": "somebody'd've", "somebodyll": "somebody'll", "somebodys": "somebody's", "someoned": "someone'd",
        "someoned've": "someone'd've", "someone'dve": "someone'd've", "someonell": "someone'll", "someones": "someone's",
        "somethingd": "something'd", "somethingd've": "something'd've", "something'dve": "something'd've", "somethingll": "something'll",
        "thats": "that's", "thered": "there'd", "thered've": "there'd've", "there'dve": "there'd've", "therere": "there're",
        "theres": "there's", "theyd": "they'd", "theyd've": "they'd've", "they'dve": "they'd've", "theyll": "they'll",
        "theyre": "they're", "theyve": "they've", "twas": "'twas", "wasnt": "wasn't", "wed've": "we'd've", "we'dve": "we'd've",
        "weve": "we've", "werent": "weren't", "whatll": "what'll", "whatre": "what're", "whats": "what's", "whatve": "what've",
        "whens": "when's", "whered": "where'd", "wheres": "where's", "whereve": "where've", "whod": "who'd", "whod've": "who'd've",
        "who'dve": "who'd've", "wholl": "who'll", "whos": "who's", "whove": "who've", "whyll": "why'll", "whyre": "why're",
        "whys": "why's", "wont": "won't", "wouldve": "would've", "wouldnt": "wouldn't", "wouldnt've": "wouldn't've",
        "wouldn'tve": "wouldn't've", "yall": "y'all", "yall'll": "y'all'll", "y'allll": "y'all'll", "yall'd've": "y'all'd've",
        "y'alld've": "y'all'd've", "y'all'dve": "y'all'd've", "youd": "you'd", "youd've": "you'd've", "you'dve": "you'd've",
        "youll": "you'll", "youre": "you're", "youve": "you've"
    }

    # 定义数字映射和冠词
    manual_map = {
        'none': '0', 'zero': '0', 'one': '1', 'two': '2', 'three': '3', 'four': '4',
        'five': '5', 'six': '6', 'seven': '7', 'eight': '8', 'nine': '9', 'ten': '10'
    }
    articles = ['a', 'an', 'the']

    # 处理标点符号
    for p in punct:
        if (p + ' ' in text or ' ' + p in text) or (re.search(comma_strip, text) is not None):
            text = text.replace(p, '')
        else:
            text = text.replace(p, ' ')
    text = period_strip.sub("", text, re.UNICODE)

    # 处理数字和冠词
    words = text.lower().split()
    processed_words = []
    for word in words:
        word = manual_map.get(word, word)
        if word not in articles:
            processed_words.append(word)

    # 处理缩略词
    for idx, word in enumerate(processed_words):
        if word in contractions:
            processed_words[idx] = contractions[word]

    return ' '.join(processed_words)

def is_numeric_data(text):
    try:
        float(text)
        return True
    except:
        return False

def options_prompt(row):
    prompt = ''
    query = row['query']
    options = row['options']
    options_prompt = 'Options:\n'
    # if A, B, C, D is not at the beginning
    flag = 0
    for i, option in enumerate(options):
        if not option.startswith(f"{chr(65 + i)}"):
            flag = 1
            break
    if flag:
        # pre-process
        for i, option in enumerate(options):
            options[i] = f"{chr(65 + i)}. {option.strip()}"
    for item in options:
        options_prompt += f'{item}\n'
    prompt += f'Question: {query}\n'
    prompt += options_prompt
    prompt += '''Answer directly with the letter of the correct option as the first character.'''
    return prompt

class PerSymRAG:
    def __init__(self,dataset_name,model_name_or_path,mod='PerSym_RAG'):
        self.work_dir = './'
        self.graph_path = os.path.join(self.work_dir,f'tmp_data/{dataset_name}/{mod}/')
        self.data_path = os.path.join(self.work_dir,f'tmp_data/{dataset_name}/')

        cache_dir = self.work_dir+f'cache_data/{dataset_name}'

        device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
        model_args = ModelArguments(model_name_or_path=model_name_or_path, pooling='wmean', normalize=True, cache_dir=cache_dir)
        tokenizer = tokenizer_cls.from_pretrained(
            model_name_or_path,
            cache_dir=cache_dir,
            use_fast=False
        )
        model = DRModelForInference.build(
            model_args=model_args,
            cache_dir=model_args.cache_dir,
        )
        model.to(device)
        model.eval()


        if not os.path.exists(self.graph_path):
            os.makedirs(self.graph_path)
        if not os.path.exists(self.data_path):
            os.makedirs(self.data_path)

        self.db_config = os.path.join(self.work_dir,f'configs/database_config.json')
        self.db_path = os.path.join(self.graph_path,'graph.db')
        self.storage = DataStorage(self.db_path,self.db_config)
        self.visuals_table_name = 'visuals'
        self.partitions_table_name = 'partitions'
        self.entities_table_name = 'entities'
        self.relations_table_name = 'relations'
        self.partition_entities_table_name = 'partition_entities'
        self.partition_relations_table_name = 'partition_relations'
        self.images_table_name = 'images'

        #for graphrag
        self.finalize_entities_table_name = 'finalize_entities'
        self.finalize_relations_table_name = 'finalize_relations'

        self.docs = {}

        asyncio.run(self.storage.create_tables_from_config())
        asyncio.run(self.storage.initialize_db())


        self.embedding_dim = 3072
        self.nodes_vdb_path = os.path.join(self.graph_path,'nodes.vdb')
        self.edges_vdb_path = os.path.join(self.graph_path,'edges.vdb')
        self.sources_vdb_path = os.path.join(self.graph_path,'sources.vdb')
        self.visuals_vdb_path = os.path.join(self.graph_path,'visuals.vdb')
        self.visrag_vdb_path = os.path.join(self.graph_path,'visrag.vdb')
        self.nodes_vdb = NanoVectorDB(self.embedding_dim,storage_file=self.nodes_vdb_path)
        self.edges_vdb = NanoVectorDB(self.embedding_dim,storage_file=self.edges_vdb_path)
        self.sources_vdb = NanoVectorDB(self.embedding_dim,storage_file=self.sources_vdb_path)
        self.visuals_vdb = NanoVectorDB(self.embedding_dim,storage_file = self.visuals_vdb_path)

        self.visrag_vdb = NanoVectorDB(2304,storage_file=self.visrag_vdb_path)
        self.merge_Threshold = 0.96
        self.encoding_model = model
        self.tokenizer = tokenizer
        self.encoded_nodes = []
        self.encoded_edges = []
        self.index_nodes = []
        self.index_edges = []
        self.topk = 5
        self.device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
        self.phi = 1

    async def query_for_retrieval(self,row, phi=1, topk=3):
        self.phi=phi
        all_result, query = await self.retrieval(row,topk)
        return all_result, query

    async def query_for_generation(self,row, phi=1, topk=3, mode = 'qa'):
        self.phi=phi
        all_result, query = await self.retrieval(row,topk)
        context = []
        for index,(key,value) in enumerate(all_result.items()):
            if index >= topk:
                break
            context.append(self.docs[key])
        answer=''
        answer = await self.generation(row,context,mode)
        return answer, all_result, query

    async def generation(self ,query ,context, mode='qa'):
        images = []
        for image in context:
            images.extend(image_split(image))
        content = [{'type':'text','text':f'The query is: {query}'}]
        image_content = []
        for image in images:
            image_content.append(dict(
            type="image_url",
            image_url={
                "url": f"data:image/jpeg;base64,{encode_PIL_image(image)}"
               }
            ))

        content = [{'type': 'text', 'text': f'The query is: \n{query}\n'}]
        if mode == 'qa':
            to_compress = [{'type': 'text', 'text': f'The query is: {query}'}]+image_content
            compress_prompt = PROMPTS['compress_images']
            message = [{'role': 'system', 'content': [{'type': 'text', 'text': compress_prompt}]}, {'role': 'user', 'content': to_compress}]
        else:
            op_prompt = options_prompt(query)
            query_content = [{'type': 'text', 'text': op_prompt}]
            to_compress = query_content + image_content
            message = [{'role': 'system', 'content': [{'type': 'text', 'text': compress_prompt}]}, {'role': 'user', 'content': to_compress}]
        
        message = [{'role': 'system', 'content': [{'type': 'text', 'text': compress_prompt}]}, {'role': 'user', 'content': to_compress}]
        compressed_images = await llm.invoke_llm(message,'gpt-4o')

        if mode == 'qa':
            content[0]['text']+=compressed_images
            message = [{'role': 'system', 'content': [{'type': 'text', 'text': PROMPTS['answering']}]},{'role': 'user', 'content': content}]
        else:
            content[0]['text']=op_prompt+'\n\n\n'+compressed_images
            message = [{'role': 'system', 'content': [{'type': 'text', 'text': PROMPTS['answering_options']}]},{'role': 'user', 'content': content}]
        answer = await llm.invoke_llm(message,'gpt-4o')
        return answer,content[0]['text']

    async def retrieval(self,query,topk):
        phi = self.phi
        encoded_query = await self.encode_query(query)
        visrag_query = self.visrag_encode_query(query)
        entities, entity_from = await self.retrieval_for_entity(encoded_query)
        relations, relations_from = await self.retrieval_for_relation(encoded_query)
        visrag_result = self.retrieval_from_visrag(visrag_query)

        final_from = {}
        for id,score in entity_from.items():
            if id in final_from:
                final_from[id] = max(final_from[id],score)
            else:
                final_from[id] = score
        for id,score in relations_from.items():
            if id in final_from.keys():
                final_from[id] = max(final_from[id],score)
            else:
                final_from[id] = score

        all_keys = set(list(final_from.keys())+list(visrag_result.keys()))
        all_result = dict()
        for key in all_keys:
            final_score = 0
            visrag_score = 0
            if key in final_from.keys():
                final_score = final_from[key]
            if key in visrag_result.keys():
                visrag_score = visrag_result[key]
            the_score = phi*final_score+(1-phi)*visrag_score
            all_result[key]=the_score
        sorted_keys = list(sorted(all_result, key=lambda k: all_result[k], reverse=True))
        n = len(sorted_keys)
        if n > topk:
            n = topk
        all_result = {key:all_result[key] for key in sorted_keys[:n]}
        return all_result ,query

    def retrieval_from_visrag(self, encoded_query,top_k=60,filter_lambda=None):
        related_embeddings = self.visrag_vdb.query(encoded_query, top_k=top_k,filter_lambda=filter_lambda)
        result = dict()
        for embed in related_embeddings:
            result[embed['__id__']]=embed['__metrics__']
        return result

    async def retrieval_for_entity(self, encoded_query,filter_lambda=None):
        related_embeddings = self.nodes_vdb.query(encoded_query,top_k=60,filter_lambda=filter_lambda)
        related_entities = [[ await self.storage.get(self.entities_table_name,['id',embed['__id__']]), embed['__metrics__']] for embed in related_embeddings]
        retrieve_from = dict()
        for related_entity in related_entities:
            if related_entity[0] == None:
                continue
            for id in related_entity[0]['source_id'].split('<|>'):
                the_source_id = id
                max_score = related_entity[1]
                if the_source_id in retrieve_from and max_score < retrieve_from[the_source_id]:
                    max_score = retrieve_from[the_source_id]
                retrieve_from[the_source_id] = max_score
        return related_entities, retrieve_from

    async def retrieval_for_relation(self, encoded_query,filter_lambda=None):
        related_embeddings = self.edges_vdb.query(encoded_query,top_k=60,filter_lambda=filter_lambda)
        related_relations = [[ await self.storage.get(self.relations_table_name,['id',embed['__id__']]), embed['__metrics__']] for embed in related_embeddings]
        retrieve_from = dict()
        for related_relation in related_relations:
            for id in related_relation[0]['source_id'].split('<|>'):
                the_source_id = id
                max_score = related_relation[1]
                if the_source_id in retrieve_from and max_score < retrieve_from[the_source_id]:
                    max_score = retrieve_from[the_source_id]
                retrieve_from[the_source_id] = max_score
        return related_relations, retrieve_from

    async def encode_query(self,query):
        encode_ = await llm.llm_embedding(query)
        return np.array(encode_,dtype=np.float32)

    def visrag_encode_query(self,query):
        id = compute_mdhash_id(query)
        content = 'Represent this query for retrieving relevant documents:'+query
        model_output = self.encoding_model(**packet_data(id,self.tokenizer,text=content))
        attention_mask = model_output.attention_mask
        hidden = model_output.last_hidden_state
        reps = weighted_mean_pooling(hidden,attention_mask)
        encode_ = F.normalize(reps,p=2,dim=1).detach().cpu().numpy()
        # encode_ = model_output.q_reps.cpu().detach().numpy()
        return encode_[0]

    async def insert(self, json_source):
        history = await self.storage.get(self.partitions_table_name, ['id', json_source['id']])
        if history != None:
            return
        nodes,edges = await self.extract_entity_from_image(json_source,json_source['id'])

        await self.merge_nodes(nodes)
        await self.merge_edges(edges)

    async def extract_entity_from_image(self,source_json,id):
        images = image_split(source_json['image'])
        nodes = []
        edges = []
        history = ''
        for image in images:
            content = [{'type': 'text', 'text': f'the image has showed below, if an image too long to upload, I will split it, with some overlaping:'}]
            content.append({'type': 'image_url', 'image_url': {"url": f"data:image/jpeg;base64,{encode_PIL_image(image)}"}})
            responses = await self.extract_by_llm(content, source_json['id'], PROMPTS['entity_extraction_from_image'])

            n_e = responses[0]
            combin_result = self.n_e_dict_combin((nodes, edges), (n_e))
            if combin_result != None:
                nodes,edges = combin_result
            history += responses[1]+'\n'
        await self.storage.upsert(self.partitions_table_name, {'id': id, 'data': history})
        return nodes, edges

    async def aparse_one_record(self,data,source_id):
        record = re.search(r"\((.*)\)", data)
        result = {'type':None,'data':None,'record':None}
        if record is None:
            return result
        record = record.group(1)
        record_attributes = split_string_by_multi_markers(
            record, [PROMPTS['DEFAULT_TUPLE_DELIMITER'], PROMPTS['ADDED_TUPLE_DELIMITER']]
        )
        if_entities = await self.entity_extraction(
            record_attributes, source_id
        )
        if if_entities is not None:
            result['type']='entity'
            result['data']=if_entities
            result['record']=data
            return result

        if_relation = await self.relationship_extraction(
            record_attributes, source_id
        )
        if if_relation is not None:
            result['type']='relation'
            result['data']=if_relation
            result['record']=data
            return result

        return result

    async def parse_records(self,records,source_id):
        records = split_string_by_multi_markers(records, [PROMPTS["DEFAULT_RECORD_DELIMITER"], PROMPTS["DEFAULT_COMPLETION_DELIMITER"]])
        all_nodes = []
        all_edges = []
        useful_records = ""
        for data in records:
            result = await self.aparse_one_record(data,source_id)
            if result['record']==None:
                continue
            if result['type']=='entity':
                all_nodes.append(result['data'])
                useful_records += result['record'] + '\n'
            elif result['type']=='relation':
                all_edges.append(result['data'])
                useful_records += result['record'] + '\n'
        return (all_nodes, all_edges),useful_records

    def n_e_dict_combin(self,old_n_e,new_n_e):
        new_nodes = new_n_e[0]
        new_edges = new_n_e[1]
        if new_nodes==[] and new_edges==[]:
            return None
        pre_nodes = old_n_e[0]
        pre_edges = old_n_e[1]
        if pre_nodes==[]:
            pre_nodes = new_nodes
        elif new_nodes!=[]:
            node_values,node_indices = most_similar_embedding(new_nodes,pre_nodes)
            for index,(value,id) in enumerate(zip(node_values,node_indices)):
                if value>self.merge_Threshold:
                    if len(pre_nodes[id]['description']) < len(new_nodes[index]['description']):
                        pre_nodes[index]['description'] = new_nodes[index]['description']
                else:
                    pre_nodes.append(new_nodes[index])
        if pre_edges==[]:
            pre_edges = new_edges
        elif new_edges!=[]:
            edge_values,edge_indices = most_similar_embedding(new_edges,pre_edges)
            for index,(value,id) in enumerate(zip(edge_values,edge_indices)):
                if value>self.merge_Threshold:
                    if len(pre_edges[id]['description']) < len(new_edges[index]['description']):
                        pre_edges[index]['description'] = new_edges[index]['description']
                else:
                    pre_edges.append(new_edges[index])
        return pre_nodes, pre_edges

    async def extract_by_llm(self,content, source_id ,system_prompt):
        context_base = dict(
            tuple_delimiter=PROMPTS["DEFAULT_TUPLE_DELIMITER"],
            record_delimiter=PROMPTS["DEFAULT_RECORD_DELIMITER"],
            completion_delimiter=PROMPTS["DEFAULT_COMPLETION_DELIMITER"],
            entity_types=",".join(PROMPTS["DEFAULT_ENTITY_TYPES"]),
        )
        hint_prompt = system_prompt.format(**context_base)
        message = [
            {
                'role': 'system',
                'content': [
                    {
                        'type': 'text',
                        'text': hint_prompt
                    }
                ]
            },
            {
                'role': 'user',
                'content': content
            }
        ]
        response = await llm.invoke_llm(message)
        if response == 'None':
            return None
        if response == None:
            response = ''
        (pre_nodes,pre_edges),response = await self.parse_records(response,source_id)
        for i in range(10):
            the_message = message.copy()
            continue_prompt = PROMPTS["entities_continue_extraction"]
            the_message.extend([{'role': 'assistant','content': [{'type':'text','text':response}]},{'role': 'user','content': [{'type':'text','text':continue_prompt}]}])
            new_records = await llm.invoke_llm(the_message)
            if new_records == None:
                # assert pre_nodes!= defaultdict(list) or pre_edges!= defaultdict(list)
                break

            (new_nodes,new_edges),useful_response = await self.parse_records(new_records,source_id)
            combin_result = self.n_e_dict_combin((pre_nodes,pre_edges),(new_nodes,new_edges))
            if combin_result == None:
                break
            else:
                pre_nodes,pre_edges = combin_result
            response += useful_response
        return (pre_nodes,pre_edges), response
            # combin_string_with_multi_markers()

    async def entity_extraction(self,record_attributes: list[str],source_id: str):
        if len(record_attributes) < 4 or record_attributes[0] != '"entity"':
            return None

        entity_type = record_attributes[2].strip('\"\'')
        entity_name = record_attributes[1].strip('\"\'')
        if not entity_name.strip('\"\''):
            return None

        entity_description = record_attributes[3]
        entity_source_id = source_id
        entity_name = entity_name
        content = entity_name+entity_description
        embedding = await llm.llm_embedding(content)
        id = compute_mdhash_id(content)
        return dict(
            id = id,
            entity_name=entity_name,
            entity_type=entity_type,
            description=entity_description,
            source_id=entity_source_id,
            embedding = embedding
        )

    async def relationship_extraction(self,record_attributes: list[str],source_id: str):
        if len(record_attributes) < 5 or record_attributes[0] != '"relationship"':
            return None
        # add this record as edge
        source = record_attributes[1].strip('\"\'')
        target = record_attributes[2].strip('\"\'')


        source, target = sorted([source, target])
        edge_description = record_attributes[3]
        edge_keywords = [keyword.strip('\'"')  for keyword in record_attributes[4].split(',')]
        edge_source_id = source_id
        weight = (
            float(record_attributes[-1]) if bool(re.match(r"^[-+]?[0-9]*\.?[0-9]+$", record_attributes[-1])) else 1.0
        )
        content = source+'|'+target + edge_description
        id = compute_mdhash_id(content)
        embedding = await llm.llm_embedding(content)
        return dict(
            id=id,
            src_name=source,
            tgt_name=target,
            weight=weight,
            description=edge_description,
            keywords='<|>'.join(edge_keywords),
            source_id=edge_source_id,
            embedding=embedding
        )

    async def merge_nodes(self,nodes):
        #Deduplication and Merging for entities
        nodes_embedding_data=[]
        for node in nodes:
            embedding = np.array(node['embedding'],dtype=np.float32)
            similar_node = self.nodes_vdb.query(embedding,top_k=1)
            if similar_node !=[]:
                sn_id,sn_score = similar_node[0]['__id__'], similar_node[0]['__metrics__']
                sn = None
                if sn_score > self.merge_Threshold:
                    #Entities with similarity above the threshold are merged.
                    sn = await self.storage.get(self.entities_table_name,['id',sn_id])
                    if len(sn['description']) < len(node['description']):
                        sn['description'] = node['description']
                    source_id = set(sn['source_id'].split('<|>'))
                    if node["source_id"] not in source_id:
                        source_id.add(node["source_id"])
                        sn['source_id'] = '<|>'.join(list(source_id))
                    await self.storage.upsert(self.entities_table_name, sn)
                    continue
            node_data = dict(
                id=node['id'],
                entity_name=node['entity_name'],
                entity_type=node['entity_type'],
                description=node['description'],
                source_id=node['source_id']
            )
            await self.storage.upsert(self.entities_table_name, node_data)
            nodes_embedding_data.append(dict(
                __vector__=np.array(embedding, dtype=np.float32),
                __id__=node['id']
            ))
        self.nodes_vdb.upsert(nodes_embedding_data)
        self.nodes_vdb.save()

    async def merge_edges(self, edges):
        #Deduplication and Merging for relationships
        edges_embedding_data = []
        for edge in edges:
            embedding = np.array(edge['embedding'], dtype=np.float32)
            similar_edge = self.edges_vdb.query(embedding, top_k=1)
            if similar_edge !=[]:
                se_id,se_score = similar_edge[0]['__id__'], similar_edge[0]['__metrics__']
                se = None
                if se_score > self.merge_Threshold:
                    #Relationships with similarity above the threshold are merged.
                    se = await self.storage.get(self.relations_table_name,['id',se_id])
                    if len(se['description']) < len(edge['description']):
                        se['description'] = edge['description']
                    source_id = set(se['source_id'].split('<|>'))
                    if edge["source_id"] not in source_id:
                        source_id.add(edge["source_id"])
                        se['source_id'] = '<|>'.join(list(source_id))
                    await self.storage.upsert(self.relations_table_name, se)
                    # print(se)
                    continue

            edge_data = dict(
                id = edge['id'],
                src_name=edge['src_name'],
                tgt_name=edge['tgt_name'],
                weight=edge['weight'],
                description=edge['description'],
                keywords=edge['keywords'],
                source_id=edge['source_id']
            )
            await self.storage.upsert(self.relations_table_name, edge_data)
            edges_embedding_data.append(dict(
                __vector__=np.array(embedding, dtype=np.float32),
                __id__=edge['id']
            ))
        self.edges_vdb.upsert(edges_embedding_data)
        self.edges_vdb.save()

async def insert_dataset(dataset_name,kg):
    query_dataset, corpus_dataset,qrels_dataset = loaddata.load_dataset(dataset_name, kg.tokenizer)
    batch_size = 10
    batch = []
    for index, corpus in enumerate(corpus_dataset):

        print(f'index: {index}')
        id = corpus['id']
        the_json = dict(
            id=id,
            type='image',
            source=encode_PIL_image(corpus['image']),
        )
        the_json['source'] = encode_PIL_image(corpus['image'])
        the_json['image'] = corpus['image']
        batch.append(the_json)

        if len(batch) == batch_size:
            await asyncio.gather(*[kg.insert(the_json) for the_json in batch])
            batch = []
    if batch != []:
        await asyncio.gather(*[kg.insert(the_json) for the_json in batch])

async def retrieval_dataset(dataset_name,kg:PerSymRAG,phi,topk=10,mode='all'):
    query_dataset, corpus_dataset,qrels_dataset = loaddata.load_dataset(dataset_name, kg.tokenizer)
    batch_size = 20
    query_batch = []
    MMR = 0
    REC = 0
    cnt = 0
    for index, query in enumerate(query_dataset):
        query_batch.append(query)
        cnt += 1
        if len(query_batch) < batch_size:
            continue
        responses = await asyncio.gather(*[
            kg.query_for_retrieval(the_query['text'],phi,topk,mode)
            for the_query in query_batch
        ])

        for (sorted_retrieve, query), the_query in zip(responses, query_batch):
            assert the_query['id'] in qrels_dataset
            answer = list(qrels_dataset[the_query['id']].keys())[0]

            if sorted_retrieve != None and answer in sorted_retrieve:
                REC += 1
                for rank, retieve in enumerate(sorted_retrieve):
                    if retieve == answer:
                        MMR += 1 / (rank + 1)
                        break
        query_batch = []

    if query_batch !=[] :
        responses = await asyncio.gather(*[
            kg.query(the_query['text'],phi)
            for the_query in query_batch
        ])

        for (sorted_retrieve, query), the_query in zip(responses, query_batch):
            assert the_query['id'] in qrels_dataset
            answer = list(qrels_dataset[the_query['id']].keys())[0]
            if sorted_retrieve != None and answer in sorted_retrieve:
                REC += 1
                for rank, retieve in enumerate(sorted_retrieve):
                    if retieve == answer:
                        MMR += 1 / (rank + 1)
                        break
    print(f'phi={phi} MMR@10:{MMR / (cnt)} RECALL@10:{REC / (cnt)}')

async def query_dataset(dataset_name, kg:PerSymRAG, phi=0.4, topk=3, mode = 'all'):
    query_dataset, corpus_dataset, qrels_dataset = loaddata.load_dataset(dataset_name, kg.tokenizer)
    q_a = loaddata.load_query_answer(dataset_name)
    batch_size = 20
    query_batch = []
    acc = 0
    cnt = 0
    mode = 'qa'
    if dataset_name in "VisRAG-Ret-Test-ArxivQA":
        mode = 'opt'
    for cnt, row in q_a.iterrows():
        query_batch.append(row)
        if len(query_batch) < batch_size:
            continue
        responses = await asyncio.gather(*[
            kg.query_for_generation(the_query, phi, topk, mode)
            for the_query in query_batch
        ])

        for (response, sorted_retrieve, query), the_query in zip(responses, query_batch):
            answer = the_query['answer']

            if response[0] == None:
                continue
            respond = response[0]
            if respond == None:
                continue
            if ('%' in respond and '%' not in answer):
                respond = respond.replace('%', '')
                if respond.isdigit() and answer.isdigit() and respond!=answer:
                    respond+='%'

            if ('%' not in respond and '%' in answer):
                answer = answer.replace('%', '')
                if respond.isdigit() and answer.isdigit() and respond!=answer:
                    answer+='%'
            # query = options_prompt(the_query)
            result = await response_judge(query,respond, answer)
            if result != None and 'Correct' in result:
                acc+=1
            else:
                retrieve_answer = qrels_dataset[the_query['query-id']].keys()
                finded = False
                for i,retrieved in enumerate(sorted_retrieve):
                    if i >= topk:
                        break
                    if retrieved in retrieve_answer:
                        finded = True
                        break
                if finded:
                    print(f'Query:{query}\nContext:{response[1]}\nResponse:{respond}\nAnswer:{answer}\n{result}')
        print(f'topk={topk} acc: {acc / (cnt + 1)}')
        query_batch = []

    if query_batch != []:
        responses = await asyncio.gather(*[
            kg.query(the_query, phi,topk,mode)
            for the_query in query_batch
        ])

        for (response, sorted_retrieve, query), the_query in zip(responses, query_batch):
            answer = the_query['answer']
            respond = response[0]
            if respond == None:
                continue
            if ('%' in respond and '%' not in answer):
                respond = respond.replace('%', '')
            if ('%' not in respond and '%' in answer):
                answer = answer.replace('%', '')
            result = await response_judge(query,respond, answer)
            if result != None and 'Correct' in result:
                acc+=1
            else:
                retrieve_answer = qrels_dataset[the_query['query-id']].keys()
                finded = False
                for i,retrieved in enumerate(sorted_retrieve):
                    if i >= topk:
                        break
                    if retrieved in retrieve_answer:
                        finded = True
                        break
                if finded:
                    print(f'Query:{query}\nContext:{response[1]}\nResponse:{respond}\nAnswer:{answer}\n{result}')
    result = f'topk={topk} acc: {acc / (cnt+1)}'
    print(result)
    return result
