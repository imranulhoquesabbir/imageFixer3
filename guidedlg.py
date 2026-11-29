"""Guide: every feature of Image Fixer, chapter by chapter, in Bangla and English (switch at the top, remembered).
Left: chapter list + search.  Right: the chapter.  F1 or the ? button opens it."""
import re
from html import escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                               QTextBrowser, QVBoxLayout)


def _ul(items):
    return "<ul>" + "".join("<li>%s</li>" % i for i in items) + "</ul>"


def _chap(cid, en_title, bn_title, en, bn):
    """en / bn = list of ('p', text) or ('ul', [items]); text may contain <b>."""
    def build(parts):
        out = []
        for kind, val in parts:
            out.append("<p>%s</p>" % val if kind == "p" else _ul(val))
        return "".join(out)
    return {"id": cid, "title": {"en": en_title, "bn": bn_title}, "html": {"en": build(en), "bn": build(bn)}}


CHAPTERS = [
    _chap("start", "Adding pictures", "ছবি যোগ করা",
          [("p", "Image Fixer works on pictures you open here. Your files are never changed until you press Save."),
           ("ul", ["<b>Add</b> (Ctrl+O): choose picture files or a PDF.",
                   "<b>Drag and drop</b> files onto the window.",
                   "<b>Paste</b> (Ctrl+V): pictures or a PDF from the clipboard.",
                   "<b>Blank page</b> (Ctrl+N): a new page of any colour and size, or a colour put on the current page as an overlay.",
                   "<b>Scan</b> (Ctrl+Shift+N): from a TWAIN / WIA scanner.",
                   "<b>Phone</b> (Ctrl+Shift+P): use your phone as a wireless scanner (scan the QR code).",
                   "<b>ID card</b> (Ctrl+Shift+U): NID front + back from picture files.",
                   "<b>Clear all</b> (red bin icon): removes every picture from the list. The files on the disk are not touched."])],
          [("p", "Image Fixer এ যে ছবি খুলবেন সেটাতেই কাজ হয়। Save চাপার আগে আপনার আসল ফাইল কখনো বদলায় না।"),
           ("ul", ["<b>Add</b> (Ctrl+O): ছবির ফাইল বা PDF বেছে নিন।",
                   "<b>Drag and drop</b>: ফাইল টেনে উইন্ডোর ওপর ছেড়ে দিন।",
                   "<b>Paste</b> (Ctrl+V): ক্লিপবোর্ড থেকে ছবি বা PDF।",
                   "<b>Blank page</b> (Ctrl+N): যেকোনো রঙ ও মাপের নতুন পাতা, অথবা বর্তমান পাতার ওপর রঙের ওভারলে।",
                   "<b>Scan</b> (Ctrl+Shift+N): TWAIN / WIA স্ক্যানার থেকে।",
                   "<b>Phone</b> (Ctrl+Shift+P): ফোনকে ওয়্যারলেস স্ক্যানার হিসেবে ব্যবহার (QR কোড স্ক্যান করুন)।",
                   "<b>ID card</b> (Ctrl+Shift+U): ছবির ফাইল থেকে NID এর সামনে + পেছন।",
                   "<b>Clear all</b> (লাল বিন আইকন): তালিকার সব ছবি সরায়। ডিস্কের ফাইল ছোঁয়া হয় না।"])]),

    _chap("layout", "The window", "উইন্ডো পরিচিতি",
          [("ul", ["<b>Top bar:</b> Add, Blank, Scan, Phone, ID card, Apply to all, save folder, Clear, Save, Help, Settings.",
                   "<b>Tool bar:</b> Select, Move, Pick, Paint, Erase, Crop, Layer, Text. The small arrow on a tool opens its other versions.",
                   "<b>Buttons above the picture:</b> Panel, Compare / Preview, Upscale, Resize, Undo, Redo, Reset.",
                   "<b>Side panel</b> (Ctrl+B shows / hides it): the tabs Adjust, Color, Shadow, Text, Picture, Textbox, Layers, Style, Numbers.",
                   "<b>Thumbnails (bottom):</b> every open picture. A dot means edited and not saved, a tick means saved.",
                   "A short line under the tool bar tells how the chosen tool works."])],
          [("ul", ["<b>ওপরের বার:</b> Add, Blank, Scan, Phone, ID card, Apply to all, সেভ ফোল্ডার, Clear, Save, Help, Settings।",
                   "<b>টুল বার:</b> Select, Move, Pick, Paint, Erase, Crop, Layer, Text। টুলের ছোট তীরে ক্লিক করলে তার অন্য রূপগুলো আসে।",
                   "<b>ছবির ওপরের বোতাম:</b> Panel, Compare / Preview, Upscale, Resize, Undo, Redo, Reset।",
                   "<b>ডান পাশের প্যানেল</b> (Ctrl+B দিয়ে দেখানো / লুকানো): Adjust, Color, Shadow, Text, Picture, Textbox, Layers, Style, Numbers ট্যাব।",
                   "<b>নিচের থাম্বনেইল:</b> খোলা সব ছবি। ● মানে এডিট হয়েছে কিন্তু সেভ হয়নি, ✓ মানে সেভ হয়েছে।",
                   "টুল বারের নিচের ছোট লাইনে বেছে নেওয়া টুল কীভাবে কাজ করে তা লেখা থাকে।"])]),

    _chap("thumbs", "Thumbnails", "থাম্বনেইল",
          [("ul", ["<b>Click</b> one picture to open it. <b>Ctrl+click</b> or <b>Shift+click</b> selects many, or drag a box. Ctrl+A selects all.",
                   "<b>Right-click</b>: Save selected, Duplicate, Print, Remove, Copy.",
                   "<b>Delete</b> removes the selected pictures from the list (files stay). <b>Ctrl+C</b> copies them.",
                   "<b>Drag a thumbnail out</b> to another program (e.g. WhatsApp, a folder): you get the picture with all its edits.",
                   "Mouse wheel over the thumbnails: next / previous picture.",
                   "<b>Ctrl+Shift+Left / Right</b> moves the page earlier / later (this is the page order of a PDF)."])],
          [("ul", ["<b>ক্লিক</b> করলে সেই ছবি খোলে। <b>Ctrl+ক্লিক</b> বা <b>Shift+ক্লিক</b> দিয়ে অনেকগুলো বাছুন, অথবা বক্স টেনে। Ctrl+A সব বাছে।",
                   "<b>রাইট-ক্লিক:</b> Save selected, Duplicate, Print, Remove, Copy।",
                   "<b>Delete</b> বাছা ছবিগুলো তালিকা থেকে সরায় (ফাইল থাকে)। <b>Ctrl+C</b> কপি করে।",
                   "<b>থাম্বনেইল টেনে বাইরে নিন</b> অন্য প্রোগ্রামে (যেমন WhatsApp, ফোল্ডার): সব এডিটসহ ছবিটা পাবেন।",
                   "থাম্বনেইলের ওপর মাউসের হুইল: পরের / আগের ছবি।",
                   "<b>Ctrl+Shift+Left / Right</b> পাতাকে আগে / পরে সরায় (এটাই PDF এর পাতার ক্রম)।"])]),

    _chap("select", "Select tools", "সিলেক্ট টুল",
          [("p", "Every change (colour, shadow, erase, fill ...) works <b>only inside the selection</b> when there is one. With no selection it works on the whole picture."),
           ("ul", ["<b>Brush (B):</b> paint the area to select. <b>Box (M)</b>, <b>Ellipse (Shift+M)</b>, <b>Lasso (L)</b> (freehand), <b>Color range (W)</b> (click a colour: every place with it is selected).",
                   "<b>Shift</b> + select = add. <b>Alt</b> + select = subtract.",
                   "<b>Deselect brush (Shift+D):</b> paint over a part selected by mistake.",
                   "Buttons: <b>All</b> (Ctrl+A), <b>None</b> (Ctrl+D), <b>Inverse</b> (Ctrl+Shift+I), <b>Grow +</b>, <b>Shrink −</b>, <b>Outline</b> on / off.",
                   "Drag <i>inside</i> a box / ellipse / lasso selection to move only its outline."])],
          [("p", "সিলেকশন থাকলে প্রতিটি পরিবর্তন (রঙ, ছায়া, ইরেজ, ফিল ...) <b>শুধু সিলেকশনের ভেতরে</b> কাজ করে। সিলেকশন না থাকলে পুরো ছবিতে।"),
           ("ul", ["<b>Brush (B):</b> যে জায়গা বাছতে চান সেখানে রং করুন। <b>Box (M)</b>, <b>Ellipse (Shift+M)</b>, <b>Lasso (L)</b> (হাতে আঁকা), <b>Color range (W)</b> (একটা রঙে ক্লিক করলে সেই রঙের সব জায়গা বাছা হয়)।",
                   "<b>Shift</b> + সিলেক্ট = যোগ। <b>Alt</b> + সিলেক্ট = বাদ।",
                   "<b>Deselect brush (Shift+D):</b> ভুল করে বাছা জায়গার ওপর রং করে বাদ দিন।",
                   "বোতাম: <b>All</b> (Ctrl+A), <b>None</b> (Ctrl+D), <b>Inverse</b> (Ctrl+Shift+I), <b>Grow +</b>, <b>Shrink −</b>, <b>Outline</b> চালু / বন্ধ।",
                   "বক্স / ellipse / lasso সিলেকশনের <i>ভেতরে</i> টানলে শুধু তার আউটলাইন সরে।"])]),

    _chap("move", "Move, copy, transform", "সরানো, কপি, ট্রান্সফর্ম",
          [("ul", ["<b>Move (V):</b> drag inside the selection to move it. The old place is filled from around it. <b>Alt + drag</b> = copy.",
                   "<b>Copy (Shift+V):</b> drag the selection: a copy is placed, the original stays.",
                   "<b>Transform (Ctrl+T):</b> Scale / Rotate, Skew, Distort, Perspective, Warp. The round handle rotates.",
                   "Keys: <b>[ ]</b> rotate 1°, <b>Ctrl+[ ]</b> 15°, <b>arrows</b> move 1 px (Shift = 10 px), <b>Shift + drag</b> = dead straight.",
                   "<b>Enter</b> applies, <b>Esc</b> cancels.",
                   "<b>Ctrl+J</b> makes the selection a layer (copy), <b>Ctrl+Shift+J</b> cuts it to a layer."])],
          [("ul", ["<b>Move (V):</b> সিলেকশনের ভেতরে টেনে সরান। পুরনো জায়গা আশপাশ থেকে ভরে যায়। <b>Alt + টান</b> = কপি।",
                   "<b>Copy (Shift+V):</b> সিলেকশন টানুন: কপি বসে, আসলটা থাকে।",
                   "<b>Transform (Ctrl+T):</b> Scale / Rotate, Skew, Distort, Perspective, Warp। গোল হ্যান্ডেল ঘোরায়।",
                   "কী: <b>[ ]</b> ১° ঘোরায়, <b>Ctrl+[ ]</b> ১৫°, <b>তীর</b> ১ px সরায় (Shift = ১০ px), <b>Shift + টান</b> = সোজা লাইনে।",
                   "<b>Enter</b> প্রয়োগ করে, <b>Esc</b> বাতিল করে।",
                   "<b>Ctrl+J</b> সিলেকশনকে লেয়ার (কপি) বানায়, <b>Ctrl+Shift+J</b> কেটে লেয়ার বানায়।"])]),

    _chap("erase", "Erase", "ইরেজ",
          [("p", "Erase removes something and fills the place with what surrounds it (paper, background)."),
           ("ul", ["<b>Brush (E)</b>, <b>Box (Shift+E)</b>, <b>Ellipse (Ctrl+E)</b>, <b>Freehand (Alt+E)</b>.",
                   "With the brush: <b>Alt + click</b> copies from that place instead.",
                   "Erase never changes anything outside the brush or the selection.",
                   "<b>Delete</b> also deletes the selection (filled from around it)."])],
          [("p", "ইরেজ কিছু মুছে সেই জায়গা আশপাশের (কাগজ, ব্যাকগ্রাউন্ড) দিয়ে ভরে দেয়।"),
           ("ul", ["<b>Brush (E)</b>, <b>Box (Shift+E)</b>, <b>Ellipse (Ctrl+E)</b>, <b>Freehand (Alt+E)</b>।",
                   "ব্রাশে <b>Alt + ক্লিক</b> করলে সেই জায়গা থেকে কপি হয়।",
                   "ব্রাশ বা সিলেকশনের বাইরে কিছুই বদলায় না।",
                   "<b>Delete</b> চাপলেও সিলেকশন মুছে আশপাশ দিয়ে ভরে।"])]),

    _chap("crop", "Crop, straighten, rotate", "ক্রপ, সোজা করা, ঘোরানো",
          [("ul", ["<b>Auto crop (A):</b> finds the page / card / book page and shows 4 corners. Drag a corner if needed, <b>Enter</b> crops and straightens.",
                   "<b>Crop (C):</b> drag a box or its handles, then Enter.",
                   "<b>Straighten (S):</b> drag the 4 points onto the 4 corners of the page, then Enter.",
                   "<b>Circle (Shift+C)</b>, <b>Oval (Ctrl+Shift+C)</b>, <b>Rounded box (Alt+C):</b> the outside becomes transparent (save as PNG). <b>Alt+X</b> crops to the shape of the selection.",
                   "<b>R / Shift+R:</b> turn 90° right / left (the selected picture or text box, otherwise the page)."])],
          [("ul", ["<b>Auto crop (A):</b> পাতা / কার্ড / বইয়ের পাতা নিজে খুঁজে ৪টা কোণ দেখায়। দরকার হলে কোণ টেনে ঠিক করুন, <b>Enter</b> দিলে ক্রপ ও সোজা হয়।",
                   "<b>Crop (C):</b> বক্স বা তার হ্যান্ডেল টানুন, তারপর Enter।",
                   "<b>Straighten (S):</b> ৪টা বিন্দু পাতার ৪ কোণে টেনে বসান, তারপর Enter।",
                   "<b>Circle (Shift+C)</b>, <b>Oval (Ctrl+Shift+C)</b>, <b>Rounded box (Alt+C):</b> বাইরের অংশ স্বচ্ছ হয় (PNG হিসেবে সেভ করুন)। <b>Alt+X</b> সিলেকশনের আকারে ক্রপ করে।",
                   "<b>R / Shift+R:</b> ৯০° ডানে / বামে ঘোরায় (বাছা ছবি বা টেক্সট বক্স, না থাকলে পাতা)।"])]),

    _chap("adjust", "Adjust tab", "Adjust ট্যাব",
          [("ul", ["Sliders: <b>Brightness, Contrast, Saturation, Vibrance, Hue, Warmth</b>. They work at once, no click needed.",
                   "Select a part first to change only that part.",
                   "The <b>apply-to-all button</b> of the tab copies all settings of this tab to the other pictures."])],
          [("ul", ["স্লাইডার: <b>Brightness, Contrast, Saturation, Vibrance, Hue, Warmth</b>। ক্লিক ছাড়াই সাথে সাথে কাজ করে।",
                   "শুধু একটা অংশ বদলাতে আগে সেই অংশ সিলেক্ট করুন।",
                   "ট্যাবের <b>apply-to-all বোতাম</b> এই ট্যাবের সব সেটিং অন্য সব ছবিতে কপি করে।"])]),

    _chap("color", "Color tab", "Color ট্যাব",
          [("ul", ["<b>Remove a stamp or mark:</b> select the stamp (Color range is the quickest), then press <b>Remove selected stamp</b>. Option: keep the dark writing under the stamp.",
                   "<b>Color range and fill:</b> choose the Color range tool, click a colour; then <b>Fill selection</b> with a colour (From picture, Paper, White, Black or any colour). Live preview shows the result first.",
                   "<b>Eyedropper (I):</b> click a colour in the picture (ink, stamp, text). Its slider appears under <b>Picked colors</b>.",
                   "Slider below 100% fades that colour into the paper, above 100% makes it stronger. <b>Change to...</b> recolours it. <b>Select this color</b> selects every place with it.",
                   "<b>Color brush (P):</b> paints with the fill colour (inside the selection only, if there is one)."])],
          [("ul", ["<b>স্ট্যাম্প বা দাগ সরানো:</b> স্ট্যাম্প সিলেক্ট করুন (Color range সবচেয়ে সহজ), তারপর <b>Remove selected stamp</b> চাপুন। অপশন: স্ট্যাম্পের নিচের কালো লেখা রেখে দেওয়া।",
                   "<b>Color range ও ফিল:</b> Color range টুল বেছে একটা রঙে ক্লিক করুন; তারপর <b>Fill selection</b> দিয়ে যেকোনো রঙে ভরুন (From picture, Paper, White, Black বা অন্য রঙ)। Live preview আগে ফলাফল দেখায়।",
                   "<b>Eyedropper (I):</b> ছবির একটা রঙে (কালি, স্ট্যাম্প, লেখা) ক্লিক করুন। তার স্লাইডার <b>Picked colors</b> এর নিচে আসে।",
                   "স্লাইডার ১০০% এর নিচে গেলে সেই রঙ কাগজে মিশে যায়, ওপরে গেলে গাঢ় হয়। <b>Change to...</b> রঙ বদলায়। <b>Select this color</b> সেই রঙের সব জায়গা সিলেক্ট করে।",
                   "<b>Color brush (P):</b> ফিল রঙ দিয়ে আঁকে (সিলেকশন থাকলে শুধু তার ভেতরে)।"])]),

    _chap("shadow", "Shadow tab (shadows on paper)", "Shadow ট্যাব (কাগজের ছায়া)",
          [("ul", ["<b>Remove shadow (one click):</b> evens out the light on a photo of a page.",
                   "<b>Make the page white (one click):</b> for a photo of a newspaper or book page: text and shapes stay, the page turns white.",
                   "Sliders: <b>Even out the light, Shadow size, Lift shadows, Whiten paper, Darken text</b>.",
                   "<b>Reset manual shadow</b> brings back the automatic result."])],
          [("ul", ["<b>Remove shadow (এক ক্লিকে):</b> পাতার ছবির আলো সমান করে।",
                   "<b>Make the page white (এক ক্লিকে):</b> খবরের কাগজ বা বইয়ের পাতার ছবির জন্য: লেখা ও আকার থাকে, পাতা সাদা হয়।",
                   "স্লাইডার: <b>Even out the light, Shadow size, Lift shadows, Whiten paper, Darken text</b>।",
                   "<b>Reset manual shadow</b> স্বয়ংক্রিয় ফলাফল ফিরিয়ে আনে।"])]),

    _chap("text", "Text tab (clarity of writing)", "Text ট্যাব (লেখা স্পষ্ট করা)",
          [("ul", ["Sliders: <b>Text sharpness, Line & shape sharpness, Faint strokes, Text darkness, Clean specks</b>.",
                   "They work at once. Select a part first to fix only that part.",
                   "<b>Reset text clarity</b> sets them back."])],
          [("ul", ["স্লাইডার: <b>Text sharpness, Line & shape sharpness, Faint strokes, Text darkness, Clean specks</b>।",
                   "সাথে সাথে কাজ করে। শুধু একটা অংশ ঠিক করতে আগে সেটা সিলেক্ট করুন।",
                   "<b>Reset text clarity</b> সব আগের অবস্থায় ফেরায়।"])]),

    _chap("picture", "Picture tab and layers", "Picture ট্যাব ও লেয়ার",
          [("ul", ["<b>Add picture:</b> puts another picture on the page as a layer (signature, stamp, photo, QR code ...).",
                   "<b>Remove background</b> and <b>Uneven / grey print paper</b> work on the selected picture layer. Changing the background starts the picture again from the original.",
                   "<b>Layers tab:</b> all pictures and text boxes on the page. Drag up / down to change which is in front.",
                   "<b>New layer (Ctrl+J)</b> / <b>Cut to layer</b>: make a layer from a selection. <b>Edit, Move, Copy, Remove</b> work on the chosen layer.",
                   "<b>Main picture</b> is always at the bottom. <b>Back to the page</b> leaves the layer.",
                   "<b>Ctrl+Alt+Up / Down</b> one step, <b>Ctrl+Alt+Shift+Up / Down</b> to the very top / bottom. <b>Ctrl+G</b> groups layers (Ctrl+click several first), <b>Ctrl+Shift+G</b> ungroups."])],
          [("ul", ["<b>Add picture:</b> পাতার ওপর আরেকটা ছবি লেয়ার হিসেবে বসায় (সই, স্ট্যাম্প, ফটো, QR কোড ...)।",
                   "<b>Remove background</b> ও <b>Uneven / grey print paper</b> বাছা ছবি-লেয়ারে কাজ করে। ব্যাকগ্রাউন্ড বদলালে ছবি আবার আসল থেকে শুরু হয়।",
                   "<b>Layers ট্যাব:</b> পাতার সব ছবি ও টেক্সট বক্স। ওপর / নিচে টেনে কোনটা সামনে থাকবে ঠিক করুন।",
                   "<b>New layer (Ctrl+J)</b> / <b>Cut to layer</b>: সিলেকশন থেকে লেয়ার বানায়। <b>Edit, Move, Copy, Remove</b> বাছা লেয়ারে কাজ করে।",
                   "<b>Main picture</b> সবসময় সবার নিচে থাকে। <b>Back to the page</b> লেয়ার থেকে বেরোয়।",
                   "<b>Ctrl+Alt+Up / Down</b> এক ধাপ, <b>Ctrl+Alt+Shift+Up / Down</b> একদম ওপরে / নিচে। <b>Ctrl+G</b> লেয়ার গ্রুপ করে (আগে Ctrl+ক্লিকে কয়েকটা বাছুন), <b>Ctrl+Shift+G</b> খোলে।"])]),

    _chap("textbox", "Text box (Aa)", "টেক্সট বক্স (Aa)",
          [("ul", ["<b>T</b> (or the Text button) makes a new text box. Write <b>Bangla or English</b> on the page.",
                   "The Textbox tab: font, size, colour, bold and more.",
                   "<b>Double-click</b> a text box to edit its text. Drag to move, use handles to resize / rotate."])],
          [("ul", ["<b>T</b> (বা Text বোতাম) নতুন টেক্সট বক্স বানায়। পাতায় <b>বাংলা বা ইংরেজি</b> লিখুন।",
                   "Textbox ট্যাবে: ফন্ট, সাইজ, রঙ, বোল্ড ইত্যাদি।",
                   "টেক্সট বক্সে <b>ডাবল-ক্লিক</b> করলে লেখা বদলানো যায়। টেনে সরান, হ্যান্ডেল দিয়ে মাপ / ঘোরানো।"])]),

    _chap("style", "Style tab (border, shadow, round corners)", "Style ট্যাব (বর্ডার, ছায়া, গোল কোণ)",
          [("ul", ["Works on the selected layer(s): pictures, QR codes, ID cards, text boxes. Select with a click, or Ctrl+click for several.",
                   "<b>Border:</b> switch on, choose colour and width. <b>Use this border on ALL layers</b>.",
                   "<b>Shadow:</b> a drop shadow that follows the shape of the layer. <b>Use this shadow on ALL layers</b>.",
                   "<b>Round the corners:</b> switch on and choose how round.",
                   "Only this tab changes these. Brightness, sharpness and shadow removal never touch them."])],
          [("ul", ["বাছা লেয়ারে কাজ করে: ছবি, QR কোড, ID কার্ড, টেক্সট বক্স। ক্লিক করে বা Ctrl+ক্লিকে কয়েকটা বাছুন।",
                   "<b>Border:</b> চালু করে রঙ ও মোটা বেছে নিন। <b>Use this border on ALL layers</b>।",
                   "<b>Shadow:</b> লেয়ারের আকার অনুযায়ী ছায়া। <b>Use this shadow on ALL layers</b>।",
                   "<b>Round the corners:</b> চালু করে কতটা গোল হবে বেছে নিন।",
                   "এগুলো শুধু এই ট্যাব বদলায়। Brightness, sharpness বা shadow removal এগুলোকে ছোঁয় না।"])]),

    _chap("numbers", "Numbers tab (page numbers)", "Numbers ট্যাব (পাতার নম্বর)",
          [("ul", ["Page numbers for <b>Print</b> and <b>All pages as one PDF</b>. The same setting as in the print screen.",
                   "In a PDF the number is real text at the edge of the paper, sharp at any zoom."])],
          [("ul", ["<b>Print</b> ও <b>All pages as one PDF</b> এর জন্য পাতার নম্বর। প্রিন্ট স্ক্রিনের সেটিংয়ের সাথে একই।",
                   "PDF এ নম্বর কাগজের কিনারায় আসল লেখা হিসেবে বসে, যত জুমই করুন স্পষ্ট থাকে।"])]),

    _chap("view", "Compare, Preview, Upscale, Resize, Undo", "Compare, Preview, Upscale, Resize, Undo",
          [("ul", ["<b>Compare (Q):</b> shows the original. <b>Shift+Q</b> = slider / side by side.",
                   "<b>Preview (F):</b> every real pixel, exactly as Save and Copy give it. <b>Ctrl+1</b> = 100%.",
                   "<b>Upscale (U):</b> makes the picture bigger and sharp, one step for each press (step size: Settings).",
                   "<b>Resize (Ctrl+Alt+I):</b> type an exact size in px, mm, cm or inch.",
                   "<b>Undo (Ctrl+Z), Redo (Ctrl+Y):</b> step by step. <b>Reset</b> goes back to the original.",
                   "<b>Zoom:</b> Ctrl + wheel, Ctrl + / Ctrl −. <b>Ctrl+0</b> fit to window. Hold <b>Space</b> and drag, or the Hand tool (H), to pan.",
                   "<b>Apply last setting to all (Ctrl+Shift+A):</b> copies only the setting you changed last to every other picture. Crop, erase and move are never copied."])],
          [("ul", ["<b>Compare (Q):</b> আসল ছবি দেখায়। <b>Shift+Q</b> = স্লাইডার / পাশাপাশি।",
                   "<b>Preview (F):</b> প্রতিটি আসল পিক্সেল, Save ও Copy ঠিক যেমন দেবে তেমন। <b>Ctrl+1</b> = ১০০%।",
                   "<b>Upscale (U):</b> ছবি বড় ও স্পষ্ট করে, প্রতি চাপে এক ধাপ (ধাপের মাপ: Settings এ)।",
                   "<b>Resize (Ctrl+Alt+I):</b> px, mm, cm বা inch এ ঠিক মাপ লিখুন।",
                   "<b>Undo (Ctrl+Z), Redo (Ctrl+Y):</b> ধাপে ধাপে। <b>Reset</b> আসল ছবিতে ফেরায়।",
                   "<b>জুম:</b> Ctrl + হুইল, Ctrl + / Ctrl −। <b>Ctrl+0</b> উইন্ডোতে ফিট। <b>Space</b> চেপে টানুন, বা Hand টুল (H), সরানোর জন্য।",
                   "<b>Apply last setting to all (Ctrl+Shift+A):</b> শেষ বদলানো সেটিংটাই শুধু অন্য সব ছবিতে কপি করে। Crop, erase, move কপি হয় না।"])]),

    _chap("save", "Saving", "সেভ করা",
          [("ul", ["<b>Save (Ctrl+S):</b> the edited picture replaces its original file (asked once). A picture from the phone / clipboard has no file: it goes to the save folder.",
                   "<b>Save as...:</b> choose folder, name and format (JPG, PNG, PDF).",
                   "<b>Save all (Ctrl+Shift+S):</b> every picture. <i>Replace the original files</i> writes over the edited ones only (an unedited picture is already the same as its file). <i>Save into a folder</i> saves all pictures in the format you choose: JPG, PNG, WEBP, TIFF, BMP, PDF (one PDF for each picture) or the same as the original.",
                   "<b>Save selected:</b> select thumbnails, then <b>Ctrl+S</b> or right-click. Two ways: <i>separately</i> (one file for each picture, replace or folder, any format) or <i>all together as one PDF</i> (one page for each picture, thumbnail order; you then choose page size and file name).",
                   "<b>All pages as one PDF (Ctrl+Shift+E):</b> all open pictures in one PDF, with optional page numbers.",
                   "<b>Save folder:</b> the folder button at the top. It is remembered. A replaced original is backed up, so Reset / Compare still show it."])],
          [("ul", ["<b>Save (Ctrl+S):</b> এডিট করা ছবি তার আসল ফাইলের জায়গায় বসে (একবার জিজ্ঞেস করে)। ফোন / ক্লিপবোর্ডের ছবির ফাইল নেই, তাই সেটা সেভ ফোল্ডারে যায়।",
                   "<b>Save as...:</b> ফোল্ডার, নাম ও ফরম্যাট (JPG, PNG, PDF) বেছে নিন।",
                   "<b>Save all (Ctrl+Shift+S):</b> সব ছবি। <i>Replace the original files</i> শুধু এডিট করাগুলো আসল ফাইলের ওপর লেখে (এডিট না করা ছবি ফাইলের সমানই আছে)। <i>Save into a folder</i> সব ছবি আপনার বাছা ফরম্যাটে রাখে: JPG, PNG, WEBP, TIFF, BMP, PDF (প্রতি ছবির আলাদা PDF) বা আসলের মতো।",
                   "<b>Save selected:</b> থাম্বনেইল বেছে <b>Ctrl+S</b> চাপুন বা রাইট-ক্লিক করুন। দুই উপায়: <i>separately</i> (প্রতি ছবির আলাদা ফাইল, replace বা folder, যেকোনো ফরম্যাট) অথবা <i>all together as one PDF</i> (প্রতি ছবি এক পাতা, থাম্বনেইলের ক্রমে; পরে পাতার মাপ ও ফাইলের নাম বাছবেন)।",
                   "<b>All pages as one PDF (Ctrl+Shift+E):</b> খোলা সব ছবি এক PDF এ, ইচ্ছে হলে পাতার নম্বরসহ।",
                   "<b>সেভ ফোল্ডার:</b> ওপরের ফোল্ডার বোতাম। মনে রাখা হয়। আসল ফাইল replace হলে তার ব্যাকআপ থাকে, তাই Reset / Compare এ আসলটা দেখা যায়।"])]),

    _chap("print", "Printing", "প্রিন্ট",
          [("ul", ["<b>Ctrl+P:</b> prints the selected pictures (2 or more selected thumbnails), otherwise the open picture. Edits are included, nothing is saved.",
                   "Image Fixer's own print screen: preview, page numbers, pages per sheet, Transform, Crop, printer choice.",
                   "<b>Settings > Print</b> can switch to another program (.exe) or the normal Windows print window.",
                   "<b>Open the print screen faster</b> keeps it ready in the background (uses a little more memory)."])],
          [("ul", ["<b>Ctrl+P:</b> বাছা ছবি (২ বা বেশি থাম্বনেইল বাছা থাকলে) প্রিন্ট করে, না হলে খোলা ছবিটা। এডিটসহ, কিছু সেভ হয় না।",
                   "Image Fixer এর নিজের প্রিন্ট স্ক্রিন: প্রিভিউ, পাতার নম্বর, এক শিটে কয়টা ছবি, Transform, Crop, প্রিন্টার বাছা।",
                   "<b>Settings > Print</b> থেকে অন্য প্রোগ্রাম (.exe) বা সাধারণ Windows প্রিন্ট উইন্ডোতে বদলানো যায়।",
                   "<b>Open the print screen faster</b> প্রিন্ট স্ক্রিন ব্যাকগ্রাউন্ডে তৈরি রাখে (একটু বেশি মেমরি লাগে)।"])]),

    _chap("sources", "Scan, Phone, ID card, Blank page", "Scan, Phone, ID card, Blank page",
          [("ul", ["<b>Scan:</b> TWAIN / WIA scanners. Can put an ID card front + back on one page.",
                   "<b>Phone:</b> shows a QR code. Scan it with your phone and send pictures wirelessly; the phone works as a scanner.",
                   "<b>ID card:</b> NID front + back from picture files (phone photo, saved scan): auto crop, real size, A4 / A5 page, border and rounded corners.",
                   "<b>Blank page:</b> a page of one colour and any size, as a new page or as an overlay on the current page."])],
          [("ul", ["<b>Scan:</b> TWAIN / WIA স্ক্যানার। ID কার্ডের সামনে + পেছন এক পাতায় বসাতে পারে।",
                   "<b>Phone:</b> একটা QR কোড দেখায়। ফোন দিয়ে স্ক্যান করে ওয়্যারলেসভাবে ছবি পাঠান; ফোন স্ক্যানারের মতো কাজ করে।",
                   "<b>ID card:</b> ছবির ফাইল (ফোনের ছবি, সেভ করা স্ক্যান) থেকে NID এর সামনে + পেছন: অটো ক্রপ, আসল মাপ, A4 / A5 পাতা, বর্ডার ও গোল কোণ।",
                   "<b>Blank page:</b> এক রঙের যেকোনো মাপের পাতা, নতুন পাতা হিসেবে বা বর্তমান পাতার ওপর ওভারলে হিসেবে।"])]),

    _chap("settings", "Settings", "সেটিংস",
          [("p", "Open with the gear icon (Ctrl+,)."),
           ("ul", ["<b>Print</b>, <b>Choose save folder</b>, <b>Keyboard shortcuts</b>, <b>Guide</b>.",
                   "<b>Picture detail:</b> sharpness on screen (Automatic ... Maximum). Choose Fast on a slow computer.",
                   "<b>Interface size:</b> Automatic, Small, Normal, Large, Extra large.",
                   "<b>Upscale step:</b> how much one click on Upscale enlarges (x1.25, x1.5, x2).",
                   "<b>Units:</b> px, mm, cm, inch. <b>Resolution (dpi):</b> 96 to 600, used for real sizes.",
                   "<b>Updates:</b> ON = the program looks for a new version on GitHub, tells you and asks before updating. OFF = it never looks."])],
          [("p", "গিয়ার আইকন দিয়ে খুলুন (Ctrl+,)।"),
           ("ul", ["<b>Print</b>, <b>Choose save folder</b>, <b>Keyboard shortcuts</b>, <b>Guide</b>।",
                   "<b>Picture detail:</b> পর্দায় ছবির স্পষ্টতা (Automatic ... Maximum)। ধীর কম্পিউটারে Fast বাছুন।",
                   "<b>Interface size:</b> Automatic, Small, Normal, Large, Extra large।",
                   "<b>Upscale step:</b> Upscale এ এক ক্লিকে কতটা বড় হবে (x1.25, x1.5, x2)।",
                   "<b>Units:</b> px, mm, cm, inch। <b>Resolution (dpi):</b> ৯৬ থেকে ৬০০, আসল মাপের হিসাবে ব্যবহার হয়।",
                   "<b>Updates:</b> ON = প্রোগ্রাম GitHub এ নতুন ভার্সন খোঁজে, জানায় ও আপডেটের আগে জিজ্ঞেস করে। OFF = কখনো খোঁজে না।"])]),
]

UI = {
    "en": {"title": "Guide", "search": "Search the guide ...", "none": "Nothing found.", "keys": "Keyboard shortcuts...",
           "close": "Close", "pick": "Choose a chapter on the left, or search."},
    "bn": {"title": "গাইড", "search": "গাইডে খুঁজুন ...", "none": "কিছু পাওয়া যায়নি।", "keys": "কীবোর্ড শর্টকাট...",
           "close": "বন্ধ", "pick": "বাঁ দিক থেকে একটা অধ্যায় বাছুন, বা খুঁজুন।"},
}

_CSS = ("<style>body{font-size:14px;line-height:1.5} h2{margin:0 0 8px 0} li{margin-bottom:5px} "
        "p{margin:6px 0}</style>")


def _plain(html):
    return re.sub(r"<[^>]+>", " ", html).lower()


class GuideDialog(QDialog):
    def __init__(self, parent, settings=None, show_keys=None):
        super().__init__(parent)
        self.settings = settings
        self._show_keys = show_keys
        lang = "bn"
        try:
            if settings is not None:
                lang = settings.value("guide_lang", "bn", type=str)
        except Exception:
            pass
        self.lang = lang if lang in ("bn", "en") else "bn"
        self.resize(940, 640)
        v = QVBoxLayout(self)
        top = QHBoxLayout()
        self.lblTitle = QLabel("")
        self.lblTitle.setStyleSheet("font-size:17px; font-weight:700")
        top.addWidget(self.lblTitle)
        top.addStretch(1)
        self.btnBn = QPushButton("বাংলা")
        self.btnEn = QPushButton("English")
        for b, code in ((self.btnBn, "bn"), (self.btnEn, "en")):
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, c=code: self.set_lang(c))
            top.addWidget(b)
        v.addLayout(top)
        body = QHBoxLayout()
        left = QVBoxLayout()
        self.edSearch = QLineEdit()
        self.edSearch.setClearButtonEnabled(True)
        self.edSearch.textChanged.connect(lambda _t: self._fill_list())
        left.addWidget(self.edSearch)
        self.lst = QListWidget()
        self.lst.setMinimumWidth(240)
        self.lst.setMaximumWidth(300)
        self.lst.currentRowChanged.connect(self._show)
        left.addWidget(self.lst, 1)
        body.addLayout(left)
        self.view = QTextBrowser()
        self.view.setOpenExternalLinks(True)
        body.addWidget(self.view, 1)
        v.addLayout(body, 1)
        bot = QHBoxLayout()
        self.btnKeys = QPushButton("")
        self.btnKeys.clicked.connect(self._keys)
        self.btnKeys.setVisible(show_keys is not None)
        bot.addWidget(self.btnKeys)
        bot.addStretch(1)
        self.btnClose = QPushButton("")
        self.btnClose.clicked.connect(self.accept)
        bot.addWidget(self.btnClose)
        v.addLayout(bot)
        self._apply_lang()

    def set_lang(self, code):
        self.lang = code
        try:
            if self.settings is not None:
                self.settings.setValue("guide_lang", code)
        except Exception:
            pass
        self._apply_lang()

    def _apply_lang(self):
        t = UI[self.lang]
        self.setWindowTitle(t["title"])
        self.lblTitle.setText(t["title"])
        self.edSearch.setPlaceholderText(t["search"])
        self.btnKeys.setText(t["keys"])
        self.btnClose.setText(t["close"])
        self.btnBn.setChecked(self.lang == "bn")
        self.btnEn.setChecked(self.lang == "en")
        self._fill_list(keep=True)

    def _matches(self, ch, q):
        if not q:
            return True
        q = q.lower()
        return q in ch["title"][self.lang].lower() or q in _plain(ch["html"][self.lang])

    def _fill_list(self, keep=False):
        cur = self.lst.currentItem().data(Qt.ItemDataRole.UserRole) if (keep and self.lst.currentItem()) else None
        q = self.edSearch.text().strip()
        self.lst.blockSignals(True)
        self.lst.clear()
        row = 0
        for i, ch in enumerate(CHAPTERS):
            if not self._matches(ch, q):
                continue
            it = QListWidgetItem("%d.  %s" % (i + 1, ch["title"][self.lang]))
            it.setData(Qt.ItemDataRole.UserRole, i)
            self.lst.addItem(it)
            if cur == i:
                row = self.lst.count() - 1
        self.lst.blockSignals(False)
        if self.lst.count():
            self.lst.setCurrentRow(row)
            self._show(row)
        else:
            self.view.setHtml(_CSS + "<p>%s</p>" % escape(UI[self.lang]["none"]))

    def _show(self, row):
        it = self.lst.item(row)
        if it is None:
            return
        ch = CHAPTERS[it.data(Qt.ItemDataRole.UserRole)]
        self.view.setHtml(_CSS + "<h2>%s</h2>%s" % (escape(ch["title"][self.lang]), ch["html"][self.lang]))

    def _keys(self):
        if self._show_keys is not None:
            self._show_keys()
