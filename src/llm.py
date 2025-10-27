import base64
import time
import openai
from openai import OpenAI
from prompt import *
import hashlib
import os
import json
import asyncio
from hashlib import md5
api_key = ''
base_url = ''
DATASET_NAME = ''
EMBED_DIR = "./tmp_data/{DATASET_NAME}/embedding"
CACHE_DIR = "./tmp_data/{DATASET_NAME}/openai_cache"
async def llm_embedding(text):
    if not os.path.exists(EMBED_DIR):
        os.mkdir(EMBED_DIR)
    hash_str = text
    cache_key = generate_cache_key(hash_str)
    cache_file = os.path.join(EMBED_DIR, f"{cache_key}.json")

    if os.path.exists(cache_file):
        with open(cache_file, "r", encoding="utf-8") as f:
            return json.load(f)['response']
    client = OpenAI(api_key=api_key,base_url=base_url)
    if not isinstance(text,list):
        text = [text]
    text = [t.replace("\n", " ")[:4096] for t in text]
    times = 20
    for i in range(times):
        try:
            response = await asyncio.to_thread(client.embeddings.create,input=text, model="text-embedding-3-large")
        except openai.APIConnectionError as e:
            print(e)
            await asyncio.sleep(i+1)
            assert i != times-1
            continue
        except openai.InternalServerError as e:
            print(e)
            await asyncio.sleep(i+1)
            assert i != times-1
            continue
        except openai.RateLimitError as e:
            print(e)
            await asyncio.sleep(i+1)
            assert i != times-1
            continue
        break

    response = response.data[0].embedding
    with open(cache_file, "w", encoding="utf-8") as f:
        json.dump({"response":response}, f, ensure_ascii=False, indent=4)
    return response


def generate_cache_key(prompt, **kwargs):
    str = prompt
    if isinstance(str,list):
        str = '\n'.join(prompt)
    return md5(str.encode()).hexdigest()

async def invoke_llm(message,model_name='gpt-4o-mini'):
    if not os.path.exists(CACHE_DIR):
        os.mkdir(CACHE_DIR)

    hash_str = model_name
    for mes in message:
        for content in mes['content']:
            if content['type'] == 'text':
                hash_str += content['text']
            elif content['type'] == 'image_url':
                hash_str += content['image_url']['url']
    cache_key = generate_cache_key(hash_str)
    cache_file = os.path.join(CACHE_DIR, f"{cache_key}.json")

    if os.path.exists(cache_file):
        with open(cache_file, "r", encoding="utf-8") as f:
            result = json.load(f)['response']
            if result == None:
                print(f'error cache file:{cache_file}')
            else:
                return result

    client = OpenAI(api_key=api_key,base_url=base_url)
    for i in range(20):
        try:
            response =  await asyncio.to_thread(
                client.chat.completions.create,
                model=model_name,
                messages=message
            )
            response = response.choices[0].message.content
            if response == None:
                print('Error: Response None')
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump({"response": response}, f, ensure_ascii=False, indent=4)
            return response
        except openai.BadRequestError as e:
            print(e)
        except openai.InternalServerError as e:
            print(e)
        except openai.APIConnectionError as e:
            print(e)

def encode_image(image_path):
    with open(image_path, "rb") as image_file:
        return base64.b64encode(image_file.read()).decode('utf-8')

def describe_image_to_message(image,system_prompt):
    image_data = image['data']
    user_prompt = image['caption']
    content = []
    if(user_prompt != ''):
        content = [
                    {
                        "type":"text",
                        "text": 'the image caption is {user_prompt}'
                    },
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{image_data}"
                        },
                    },
                ]
    else:
        content = [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{image_data}"
                        },
                    },
                ]
    message = [
        {"role": "system", "content": [
            {
                "type": "text",
                "text": system_prompt
            },
        ]
        },
        {
            "role": "user",
            "content": content,
        }
    ]

    return message

async def multimodal_query(system_prompt,entities,relations,sources):
    content = []
    entity_content = '---Entities---\n'
    relation_content = '---Relations---\n'
    for entity in entities:
        entity_content += entity['entity_name'] + ': ' + entity['description'] + '\n'
    for relation in relations:
        relation_content += relation['src_name'] + relation['tgt_name'] + ': ' + relation['description'] + '\n'

    if not os.path.exists(CACHE_DIR):
        os.mkdir(CACHE_DIR)
    cache_key = generate_cache_key(entity_content+relation_content+system_prompt)
    cache_file = os.path.join(CACHE_DIR, f"{cache_key}.json")

    if os.path.exists(cache_file):
        with open(cache_file, "r", encoding="utf-8") as f:
            return json.load(f)['response']

    content.extend([{
        "type": "text",
        "text": entity_content
        },{
        "type": "text",
        "text": relation_content
        }
    ])

    for source in sources:
        if source[1] == 'doc':
            content.append({
               "type":"text",
               "text": source[0]
           })
        if source[1] == 'img':
            if source[0]['caption'] != '':
                content.extend([{
                    "type": "text",
                    "text": f"the caption for next image is {source[0]['caption']}"
                },{
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:image/jpeg;base64,{source[0]['data']}"
                    },
                }])
            else:
                content.append({
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:image/jpeg;base64,{source[0]['data']}"
                    },
                })
    message = [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": content,
        }
    ]
    response = await invoke_llm(message)
    response = response.choices[0].message.content
    with open(cache_file, "w", encoding="utf-8") as f:
        json.dump({"response":response}, f, ensure_ascii=False, indent=4)
    return response


