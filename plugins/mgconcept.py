import asyncio
import urllib
import urllib.parse
import requests
import json
import subprocess
from pyrogram.types.messages_and_media import message
import helper
from pyromod import listen
import pyromod.listen.listen as pyromod_listen
from pyrogram.types import Message
import tgcrypto
import pyrogram
from pyrogram import Client, filters
from pyrogram.types.messages_and_media import message
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from pyrogram.errors import FloodWait
import time
from pyrogram.types import User, Message
from p_bar import progress_bar
from subprocess import getstatusoutput
import logging
import os
import sys
import re
from pyrogram import Client as bot
import cloudscraper
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad
from base64 import b64encode, b64decode
def decode(tn):
  key = "638udh3829162018".encode("utf8")
  encrypted_data, encoded_iv = tn.rsplit(":", 1)
  ciphertext = b64decode(encrypted_data, validate=True)
  iv = b64decode(encoded_iv, validate=True)
  if len(iv) != AES.block_size:
    raise ValueError("MGConcept link contains an invalid IV")
  cipher = AES.new(key, AES.MODE_CBC, iv)
  plaintext = unpad(cipher.decrypt(ciphertext), AES.block_size)
  return plaintext.decode("utf-8")
@bot.on_message(filters.command(["mgconcept"]))
async def account_login(bot: Client, m: Message):
    global cancel
    cancel = False
    editable = await m.reply_text(
        "Send **ID & Password** in this manner otherwise bot will not respond.\n\nSend like this:-  **ID*Password**")
    rwa_url = "https://mgconceptapi.classx.co.in/post/userLogin"
    hdr = {"Auth-Key": "appxapi",
           "User-Id": "-2",
           "Authorization": "",
           "User_app_category": "",
           "Language": "en",
           "Content-Type": "application/x-www-form-urlencoded",
           "Content-Length": "233",
           "Accept-Encoding": "gzip, deflate",
           "User-Agent": "okhttp/4.9.1"
          }
    info = {"email": "", "password": ""}
    #7355971781*73559717
    pyromod_listen.loop = asyncio.get_running_loop()
    input1: Message = await bot.listen(editable.chat.id)
    raw_text = input1.text
    info["email"] = raw_text.split("*")[0]
    info["password"] = raw_text.split("*")[1]
    await input1.delete(True)
    scraper = cloudscraper.create_scraper()
    res = scraper.post(rwa_url, data=info, headers=hdr).content
    output = json.loads(res)
    #print(output)
    userid = output["data"]["userid"]
    token = output["data"]["token"]
    hdr1 = {
        "Host": "mgconceptapi.classx.co.in",
        "Client-Service": "Appx",
        "Auth-Key": "appxapi",
        "User-Id": userid,
        "Authorization": token
        }
    #print(userid)
    #print(token)
    cour_url = "https://mgconceptapi.classx.co.in/get/mycourse?userid="
    res1 = scraper.get("https://mgconceptapi.classx.co.in/get/mycourse?userid="+userid, headers=hdr1, timeout=30)
    try:
        course_response = res1.json()
    except ValueError:
        await editable.edit(f"MGConcept server returned an invalid response (HTTP {res1.status_code}). Please try again later.")
        return
    if res1.status_code != 200 or not isinstance(course_response, dict) or "data" not in course_response:
        await editable.edit(f"MGConcept course request failed (HTTP {res1.status_code}). Please try again later.")
        return
    b_data = course_response["data"]
    if not isinstance(b_data, list) or not b_data:
        await editable.edit("**Login successful, but no courses were returned by MGConcept.**")
        return
    cool = ""
    for data in b_data:
        t_name1 =data['course_name']
        FFF = "**BATCH-ID - BATCH NAME - INSTRUCTOR**"
        aa = f"<code>{str(str(data['id']))}</code> - <b>{html.escape(str(data['course_name']))}</b>\n\n"
        if len(f'{cool}{aa}') > 4096:
            logging.warning("MGConcept batch list exceeded Telegram message limit; list may be incomplete")
            cool = ""
        cool += aa
    await editable.edit("**login Successful**")
    if not cool.strip():
        await editable.edit("MGConcept returned course data, but no readable batch list was generated. Please retry or share the selected account's response details.")
        return
    await editable.edit(f"You have these batches:\n\n{FFF}\n\n{cool}")
    editable1 = await m.reply_text("**Now send the Batch ID to Download**")
    input2 = message = await bot.listen(editable.chat.id)
    raw_text2 = input2.text
    await input2.delete(True)
    await editable1.delete(True)
    course_detail_response = scraper.get("https://mgconceptapi.classx.co.in/get/course_by_id?id=" + raw_text2,headers=hdr1, timeout=30).json()
    course_title = course_detail_response["data"][0]["course_name"]
    subjects_response_content = scraper.get("https://mgconceptapi.classx.co.in/get/allsubjectfrmlivecourseclass?courseid=" + raw_text2,headers=hdr1, timeout=30).content
    output0 = json.loads(subjects_response_content)
    subjID = output0["data"]
    cool = ""
    vj = ""
    for sub in subjID:
      subjid = sub["subjectid"]
      idid = f"{subjid}&"
      subjname = sub["subject_name"]
      aa = f"<code>{html.escape(str(subjid))}</code> - <b>{html.escape(str(subjname))}</b>\n\n"
      cool += aa
      vj += idid
    if not isinstance(subjID, list) or not subjID or not cool.strip():
      await editable.edit("Selected batch returned no subjects from MGConcept. Login worked, but this batch's subject list is empty or unavailable. Try another batch ID.")
      return
    await editable.edit(cool)
    editable1= await m.reply_text(f"Now send the <b>Topic IDs</b> to Download\n\nSend like this <code>1&amp;2&amp;3&amp;4</code> so on\nor copy paste or edit <b>below ids</b> according to you :\n\n<b>Enter this to download full batch :-</b>\n<code>{html.escape(vj)}</code>")
    input3 = message = await bot.listen(editable.chat.id)
    raw_text3 = input3.text
    await input3.delete(True)
    await editable1.delete(True)
    prog = await editable.edit("**Extracting Videos Links Please Wait  📥 **")
    try:
        mm = "MgConcept-Institute"
        xv = raw_text3.split('&')
        for y in range(0,len(xv)):
            raw_text3 =xv[y]
            topic_url = "https://mgconceptapi.classx.co.in/get/alltopicfrmlivecourseclass?courseid=" + raw_text2 + "&subjectid=" + raw_text3
            res3 = scraper.get(topic_url, headers=hdr1, timeout=30)
            try:
                topic_response = res3.json()
            except ValueError:
                await m.reply_text(f"MGConcept topic API returned non-JSON data (HTTP {res3.status_code}, subject ID {raw_text3}).")
                return
            if res3.status_code != 200 or not isinstance(topic_response, dict) or "data" not in topic_response:
                await m.reply_text(f"MGConcept topic request failed (HTTP {res3.status_code}, subject ID {raw_text3}).")
                return
            b_data2 = topic_response["data"]
            for data in b_data2:
                t_name = (data["topic_name"])
                tid = (data["topicid"])
                logging.info("MGConcept processing topic_id=%s", tid)
                hdr11 = {
                        "Host": "mgconceptapi.classx.co.in",
                        "Client-Service": "Appx",
                        "Auth-Key": "appxapi",
                        "User-Id": userid,
                        "Authorization": token
                        }
                        
                res4_response = scraper.get("https://mgconceptapi.classx.co.in/get/livecourseclassbycoursesubtopconceptapiv3?courseid=" + raw_text2 + "&subjectid=" + raw_text3 + "&topicid=" + tid + "&start=-1",headers=hdr11, timeout=30)
                try:
                    res4 = res4_response.json()
                except ValueError:
                    await m.reply_text(f"MGConcept video API returned non-JSON data (HTTP {res4_response.status_code}, topic ID {tid}).")
                    return
                if res4_response.status_code != 200 or not isinstance(res4, dict) or "data" not in res4:
                    await m.reply_text(f"MGConcept video request failed (HTTP {res4_response.status_code}, topic ID {tid}).")
                    return
                topicid = res4["data"]
                if not isinstance(topicid, list):
                    logging.warning("MGConcept topic response data is not a list (topic_id=%s)", tid)
                    continue
                logging.info("MGConcept topic_id=%s returned %d resources", tid, len(topicid))
                for data in topicid:
                  title = data.get("Title", "Untitled")
                  for link_key in ("download_link", "pdf_link"):
                    encrypted_link = data.get(link_key)
                    if not encrypted_link:
                      continue
                    try:
                      decoded_url = decode(encrypted_link)
                    except Exception as decode_error:
                      logging.warning("MGConcept could not decode %s for %s: %s", link_key, title, decode_error)
                      continue
                    if decoded_url:
                      with open(f"{mm} - {course_title}.txt", "a", encoding="utf-8") as output_file:
                        output_file.write(f"{title}:{decoded_url}\n")
        await prog.delete(True)        
        await m.reply_document(f"{mm} - {course_title}.txt",caption = f"<code>{html.escape(mm + ' - ' + str(course_title))}</code>" )
        os.remove(f"{mm} - {course_title}.txt")
        await editable.delete(True)
    except Exception as e:
        await m.reply_text(str(e))