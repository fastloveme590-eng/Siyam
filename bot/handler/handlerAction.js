const createFuncMessage = global.utils.message;
const handlerCheckDB = require("./handlerCheckData.js");

module.exports = (api, threadModel, userModel, dashBoardModel, globalModel, usersData, threadsData, dashBoardData, globalData) => {
	const handlerEvents = require(process.env.NODE_ENV == 'development' ? "./handlerEvents.dev.js" : "./handlerEvents.js")(api, threadModel, userModel, dashBoardModel, globalModel, usersData, threadsData, dashBoardData, globalData);

	return async function (event) {
		// Check if the bot is in the inbox and anti inbox is enabled
		if (
			global.GoatBot.config.antiInbox == true &&
			(event.senderID == event.threadID || event.userID == event.senderID || event.isGroup == false) &&
			(event.senderID || event.userID || event.isGroup == false)
		)
			return;

		const message = createFuncMessage(api, event);
		if (typeof global.siyamCallOnly !== "boolean") {
			try {
				const _st = JSON.parse(require("fs").readFileSync(process.cwd() + "/call_focus_mode.json", "utf8"));
				global.siyamCallOnly = Boolean(_st.callOnly);
			} catch (_) {
				global.siyamCallOnly = false;
			}
		}
		if (event.type === "message" || event.type === "message_reply") {
			const _raw = String(event.body || "").trim().toLowerCase();
			const _admins = (global.GoatBot.config.adminBot || []).map(String);
			const _isAdmin = _admins.includes(String(event.senderID || ""));
			if (_isAdmin && (_raw === "z" || _raw === "zz")) {
				global.siyamCallOnly = (_raw === "z");
				try {
					require("fs").writeFileSync(process.cwd() + "/call_focus_mode.json", JSON.stringify({ callOnly: global.siyamCallOnly }));
				} catch (_) {}
				return api.sendMessage(
					global.siyamCallOnly
						? "🔇 Call-Only Mode ON! শুধু কল কমান্ড কাজ করবে (auto-time ও অন্য সব বন্ধ)। নরমাল করতে লিখুন: zz"
						: "✅ Normal Mode ON! সব কমান্ড ও auto-time আবার চালু হলো।",
					event.threadID,
					event.messageID
				);
			}
			if (global.siyamCallOnly) {
				const _pfx = String(global.GoatBot.config.prefix || "!").toLowerCase();
				const _clean = _raw.startsWith(_pfx) ? _raw.slice(_pfx.length).trim() : _raw;
				const _first = _clean.split(/\s+/)[0] || "";
				const _isCall = /^(call|vcall|mic|eco|echo|jam|bg|bgvol|bv|mv|main|vol|callstatus)$/.test(_first);
				if (!_isCall) return;
			}
		}

		await handlerCheckDB(usersData, threadsData, event);
		const handlerChat = await handlerEvents(event, message);
		if (!handlerChat)
			return;
		if(global.GoatBot.config?.approval){
	   const approvedtid = await globalData.get("approved", "data", {});
			if (!approvedtid.approved) {
				approvedtid.approved = [];
				await globalData.set("approved", approvedtid, "data");
			}
if (!approvedtid.approved.includes(event.threadID)) return;
	}
		const {
			onAnyEvent, onFirstChat, onStart, onChat,
			onReply, onEvent, handlerEvent, onReaction,
			typ, presence, read_receipt
		} = handlerChat;


		onAnyEvent();
		switch (event.type) {
			case "message":
			case "message_reply":
			case "message_unsend":
				if (!global.siyamCallOnly) { onFirstChat(); onChat(); }
				onStart();
				onReply();
				break;
			case "event":
				handlerEvent();
				onEvent();
				break;
			case "message_reaction":
				onReaction();
				const { delete: del, kick } = global.GoatBot.config?.reactBy;

        if (del.includes(event.reaction)) {
       if (event.senderID === api.getCurrentUserID()) {
				 if ( global.GoatBot.config?.adminBot?.includes(event.userID)
            ) {
              api.unsendMessage(event.messageID);
            }
          }
				}
				if (kick.includes(event.reaction)){
					if ( global.GoatBot.config?.adminBot?.includes(event.userID)
            ) {
				api.removeUserFromGroup(event.senderID, event.threadID, (err) => { if (err) return console.log(err) });
					}
				}
				break;
			case "typ":
				typ();
				break;
			case "presence":
				presence();
				break;
			case "read_receipt":
				read_receipt();
				break;
			// case "friend_request_received":
			// { /* code block */ }
			// break;

			// case "friend_request_cancel"
			// { /* code block */ }
			// break;
			default:
				break;
		}
	};
};