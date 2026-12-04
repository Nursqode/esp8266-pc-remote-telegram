#if defined(ESP8266)
  #include <ESP8266WiFi.h>
#else
  #include <WiFi.h>
#endif

#include <WiFiClientSecure.h>
#include <WiFiUdp.h>
#include <WakeOnLan.h>
#include <UniversalTelegramBot.h>
#include <ArduinoJson.h>

// ==========================================
// НАСТРОЙКИ ПОЛЬЗОВАТЕЛЯ
// ==========================================
const char* ssid     = "YOUR_WIFI_SSID";
const char* password = "YOUR_WIFI_PASSWORD";

#define BOT_TOKEN "YOUR_TELEGRAM_BOT_TOKEN"
#define CHAT_ID   "YOUR_TELEGRAM_USER_ID"

// Параметры целевого ПК
const char* TARGET_MAC = "XX:XX:XX:XX:XX:XX";
IPAddress pcIp(192, 168, 1, 100);
const uint16_t PC_PORT = 8888;

// ==========================================
WiFiClientSecure secured_client;
UniversalTelegramBot bot(BOT_TOKEN, secured_client);
WiFiUDP udp;
WakeOnLan WOL(udp);

const unsigned long BOT_CHECK_INTERVAL = 1000;
unsigned long last_time_checked = 0;

// Авто-мониторинг состояния ПК (уведомление при выключении/зависании)
const unsigned long PC_WATCH_INTERVAL = 30000; // Проверка раз в 30 сек
unsigned long last_pc_watch = 0;
bool wasPcOnline = false;
int offlineStrikes = 0;

// Безопасный флаг перезагрузки платы (защита от бутлупа)
bool needRestart = false;
// Ожидание ввода названия песни для YouTube
bool waitingForSong = false;
// Ожидание ввода времени для перемотки
bool waitingForSeek = false;
// Текущая страница плейлиста
int playlistPage = 1;

// Быстрая проверка доступности порта ПК
bool checkPcPort() {
  WiFiClient client;
  client.setTimeout(200);
  if (client.connect(pcIp, PC_PORT)) {
    client.stop();
    return true;
  }
  return false;
}

// Автоматический поиск ПК (даже если роутер сменил его IP)
bool findPc() {
  if (checkPcPort()) {
    return true;
  }

  IPAddress bcast = WOL.calculateBroadcastAddress(WiFi.localIP(), WiFi.subnetMask());
  udp.beginPacket(bcast, PC_PORT);
  udp.write((const uint8_t*)"PING", 4);
  udp.endPacket();

  unsigned long start = millis();
  while (millis() - start < 350) {
    if (udp.parsePacket() > 0) {
      IPAddress foundIp = udp.remoteIP();
      char buf[16];
      int len = udp.read(buf, sizeof(buf) - 1);
      if (len > 0) {
        buf[len] = '\0';
        if (strstr(buf, "PONG") != NULL) {
          pcIp = foundIp;
          return true;
        }
      }
    }
    delay(10);
  }
  return false;
}

// Отправка команды на ПК по прямому каналу TCP
String sendTcpCommand(const char* cmd, unsigned long timeoutMs = 1200) {
  if (!findPc()) {
    return "";
  }

  WiFiClient client;
  client.setTimeout(timeoutMs);
  if (!client.connect(pcIp, PC_PORT)) {
    return "";
  }
  client.println(cmd);
  String response = client.readStringUntil('\n');
  response.trim();
  client.stop();

  wasPcOnline = true;
  offlineStrikes = 0;
  return response;
}

void showMenu(String chat_id, String title = "") {
  String welcome = title;
  if (welcome.length() == 0) {
    welcome = "🎮 Главная панель управления ПК\n\n";
    welcome += "• ⚡ Включить ПК — Wake-on-LAN\n";
    welcome += "• 🛑 Выключить / 🔄 Перезагрузить — с подтверждением\n";
    welcome += "• 📊 Состояние ПК — CPU, ОЗУ, диски, активная программа\n";
    welcome += "• 📸 Скриншот — фото каждого монитора\n";
    welcome += "• ⏳ Таймер выкл. — отложенное выключение\n";
    welcome += "• 🎵 Медиа / Звук — пауза, громкость, трек\n";
    welcome += "• 📋 Программы — список и закрытие программ\n";
    welcome += "• 🖥 Погасить экраны — выключить мониторы без сна\n";
    welcome += "• 🛠 RustDesk — перезапуск удалённого доступа\n";
    welcome += "• 📡 Статус платы — диагностика ESP8266";
  }

  String keyboardJson = "["
    "[\"⚡ Включить ПК\", \"🛑 Выключить ПК\"],"
    "[\"📊 Состояние ПК\", \"📸 Скриншот\"],"
    "[\"🌙 Спящий режим\", \"🔄 Перезагрузить ПК\"],"
    "[\"⏳ Таймер выкл.\", \"🎵 Медиа / Звук\"],"
    "[\"📋 Программы\", \"🔒 Заблокировать\"],"
    "[\"🖥 Погасить экраны\", \"🛠 RustDesk\"],"
    "[\"📡 Статус платы\"]"
  "]";

  bot.sendMessageWithReplyKeyboard(chat_id, welcome, "", keyboardJson, true, false, false);
}

void showMediaMenu(String chat_id, String header = "") {
  String kb = "["
    "[\"⏯ Пауза / Плей\", \"🔇 Mute\"],"
    "[\"⏮ Пред. трек\", \"⏭ След. трек\"],"
    "[\"🔉 Тише\", \"🔊 Громче\"],"
    "[\"⏩ Перемотать\", \"🔁 Повтор\"],"
    "[\"📜 Плейлист\", \"🎶 Включить песню\"],"
    "[\"🎧 Сменить вывод\", \"⬅️ Назад в меню\"]"
  "]";
  if (header.length() > 0) {
    header.replace("@@", "\n");
    bot.sendMessageWithReplyKeyboard(chat_id, header, "", kb, true, false, false);
    return;
  }
  String res = sendTcpCommand("MEDIA_STATUS", 3500);
  if (res.length() == 0) {
    bot.sendMessageWithReplyKeyboard(chat_id, "🔴 Компьютер не в сети.", "", kb, true, false, false);
  } else {
    res.replace("@@", "\n");
    bot.sendMessageWithReplyKeyboard(chat_id, res, "", kb, true, false, false);
  }
}

void showPlaylistMenu(String chat_id, int page, String header = "") {
  String cmd = "GET_PLAYLIST " + String(page);
  String res = sendTcpCommand(cmd.c_str(), 2000);
  if (res.length() == 0) {
    bot.sendMessage(chat_id, "🔴 Компьютер не в сети.", "");
    return;
  }
  if (res == "EMPTY") {
    bot.sendMessage(chat_id, "📜 Плейлист пуст. Отправьте в чат ссылку на плейлист YouTube.", "");
    return;
  }

  int p1 = res.indexOf('|');
  int p2 = res.indexOf('|', p1 + 1);
  if (p1 < 0 || p2 < 0) {
    bot.sendMessage(chat_id, "⚠️ Ошибка чтения плейлиста.", "");
    return;
  }
  int curPage = res.substring(0, p1).toInt();
  int totPages = res.substring(p1 + 1, p2).toInt();
  playlistPage = curPage;

  String msg = header.length() > 0 ? (header + "\n\n") : "";
  msg += "📜 Плейлист (стр. " + String(curPage) + "/" + String(totPages) + ") — выберите трек:";

  String kb = "[";
  int start = p2 + 1;
  int count = 0;
  while (start < (int)res.length()) {
    int sep = res.indexOf('|', start);
    String item = (sep == -1) ? res.substring(start) : res.substring(start, sep);
    item.trim();
    if (item.length() > 0) {
      if (count % 2 == 0) {
        if (count > 0) kb += ",";
        kb += "[";
      } else {
        kb += ",";
      }
      kb += "\"🎵 " + item + "\"";
      if (count % 2 == 1) kb += "]";
      count++;
    }
    if (sep == -1) break;
    start = sep + 1;
  }
  if (count % 2 == 1) kb += "]";
  if (count > 0) kb += ",";
  kb += "[\"⬅️ Пред. стр.\", \"➡️ След. стр.\"],";
  kb += "[\"⬅️ Назад в медиа\"]]";

  bot.sendMessageWithReplyKeyboard(chat_id, msg, "", kb, true, false, false);
}

void handlePlaySongResult(String chat_id, String res, bool openMediaIfSingle = false) {
  if (res.length() == 0) {
    bot.sendMessage(chat_id, "🔴 Компьютер не в сети.", "");
    return;
  }
  if (res.startsWith("PLAYLIST|")) {
    int p1 = res.indexOf('|');
    int p2 = res.indexOf('|', p1 + 1);
    String cnt = (p2 > p1) ? res.substring(p1 + 1, p2) : "";
    String url = (p2 > 0) ? res.substring(p2 + 1) : "";
    String hdr = "▶️ Включаю плейлист (" + cnt + " треков):\n" + url;
    showPlaylistMenu(chat_id, 1, hdr);
    return;
  }
  if (openMediaIfSingle) {
    showMediaMenu(chat_id, res);
  } else {
    res.replace("@@", "\n");
    bot.sendMessage(chat_id, res, "");
  }
}

void sendMediaCommand(String chat_id, const char* cmd) {
  String res = sendTcpCommand(cmd, 3500);
  if (res.length() == 0) {
    bot.sendMessage(chat_id, "🔴 Компьютер не в сети.", "");
  } else {
    res.replace("@@", "\n");
    bot.sendMessage(chat_id, res, "");
  }
}

void showTimerMenu(String chat_id) {
  String kb = "["
    "[\"⏳ 30 мин\", \"⏳ 1 час\"],"
    "[\"⏳ 2 часа\", \"❌ Отменить таймер\"],"
    "[\"⬅️ Назад в меню\"]"
  "]";
  bot.sendMessageWithReplyKeyboard(chat_id, "⏳ Выберите таймер выключения ПК:", "", kb, true, false, false);
}

void showAppsMenu(String chat_id, String header = "") {
  String res = sendTcpCommand("GET_APPS", 1500);
  if (res.length() == 0) {
    bot.sendMessage(chat_id, "🔴 Компьютер не в сети.", "");
    return;
  }

  String kb = "[";
  String msg = header.length() ? (header + "\n\n") : "";
  if (res == "NONE") {
    msg += "📋 Открытых программ не найдено.";
  } else {
    msg += "📋 Запущенные программы (нажмите, чтобы принудительно закрыть):";
    int start = 0;
    int count = 0;
    while (start < (int)res.length()) {
      int comma = res.indexOf(',', start);
      String app = (comma == -1) ? res.substring(start) : res.substring(start, comma);
      app.trim();
      if (app.length() > 0) {
        if (count % 2 == 0) {
          if (count > 0) kb += ",";
          kb += "[";
        } else {
          kb += ",";
        }
        kb += "\"❌ " + app + "\"";
        if (count % 2 == 1) kb += "]";
        count++;
      }
      if (comma == -1) break;
      start = comma + 1;
    }
    if (count % 2 == 1) kb += "]";
    if (count > 0) kb += ",";
  }
  kb += "[\"🔄 Обновить список\", \"⬅️ Назад в меню\"]]";
  bot.sendMessageWithReplyKeyboard(chat_id, msg, "", kb, true, false, false);
}

void handleNewMessages(int numNewMessages) {
  for (int i = 0; i < numNewMessages; i++) {
    String chat_id = String(bot.messages[i].chat_id);
    String text = bot.messages[i].text;

    if (chat_id != CHAT_ID) {
      bot.sendMessage(chat_id, "⛔ Доступ запрещен.", "");
      continue;
    }

    if (text == "/start" || text == "/menu" || text.indexOf("Назад в меню") >= 0 || text.indexOf("Отмена") >= 0) {
      waitingForSong = false;
      waitingForSeek = false;
      showMenu(chat_id, text.indexOf("Отмена") >= 0 ? "❌ Действие отменено." : "");
      continue;
    }

    if (waitingForSong && !text.startsWith("/")) {
      waitingForSong = false;
      String cmd = "PLAY_SONG " + text;
      String res = sendTcpCommand(cmd.c_str(), 8000);
      handlePlaySongResult(chat_id, res, true);
      continue;
    }
    waitingForSong = false;

    if (waitingForSeek && !text.startsWith("/")) {
      waitingForSeek = false;
      String arg = text;
      if (text.indexOf("-30 сек") >= 0) arg = "-30";
      else if (text.indexOf("+30 сек") >= 0) arg = "+30";
      else if (text.indexOf("0:00") >= 0) arg = "0:00";

      String cmd = "SEEK " + arg;
      String res = sendTcpCommand(cmd.c_str(), 3800);
      if (res.length() == 0) {
        showMediaMenu(chat_id, "🔴 Компьютер не в сети.");
      } else {
        showMediaMenu(chat_id, res);
      }
      continue;
    }
    waitingForSeek = false;

    // Если пользователь просто прислал ссылку на YouTube — сразу открываем её в новом окне Chrome
    if (text.indexOf("youtube.com/") >= 0 || text.indexOf("youtu.be/") >= 0) {
      String cmd = "PLAY_SONG " + text;
      String res = sendTcpCommand(cmd.c_str(), 8000);
      handlePlaySongResult(chat_id, res, false);
      continue;
    }

    if (text.indexOf("Включить") >= 0 && text.indexOf("ПК") >= 0 || text == "/wol") {
      WOL.sendMagicPacket(TARGET_MAC);
      bot.sendMessage(chat_id, "⚡ Сигнал включения (Wake-on-LAN) отправлен на ПК!\nКак только Windows загрузится, бот пришлет уведомление.", "");
    } 
    else if (text.indexOf("Состояние") >= 0 || text.indexOf("Статус ПК") >= 0 || text == "/ping") {
      String res = sendTcpCommand("PING", 1500);
      if (res.length() == 0) {
        String msg = "🔴 Компьютер: ВЫКЛЮЧЕН (не в сети)\n\n";
        msg += "Нажмите [ ⚡ Включить ПК ], чтобы запустить его по Wake-on-LAN.";
        bot.sendMessage(chat_id, msg, "");
      } else {
        res.replace("@@", "\n");
        String msg = "💻 Компьютер: ВКЛЮЧЕН (в сети)\n\n" + res;
        bot.sendMessage(chat_id, msg, "");
      }
    }
    // Подтверждение выключения
    else if (text.indexOf("Да, выключить") >= 0) {
      String res = sendTcpCommand("SHUTDOWN", 900);
      if (res.length() == 0) {
        showMenu(chat_id, "🔴 Компьютер уже выключен.");
      } else {
        wasPcOnline = false;
        offlineStrikes = 0;
        showMenu(chat_id, "🛑 Команда принята. Компьютер выключается...");
      }
    }
    else if (text.indexOf("Выключить") >= 0 || text == "/shutdown") {
      String kb = "[[\"✅ Да, выключить\", \"❌ Отмена\"]]";
      bot.sendMessageWithReplyKeyboard(chat_id, "⚠️ Вы уверены, что хотите выключить компьютер?", "", kb, true, false, false);
    }
    // Подтверждение перезагрузки
    else if (text.indexOf("Да, перезагрузить") >= 0) {
      String res = sendTcpCommand("RESTART", 900);
      if (res.length() == 0) {
        showMenu(chat_id, "🔴 Компьютер не в сети.");
      } else {
        wasPcOnline = false;
        offlineStrikes = 0;
        showMenu(chat_id, "🔄 Выполняется перезагрузка Windows...");
      }
    }
    else if (text.indexOf("Перезагруз") >= 0 || text == "/restart") {
      String kb = "[[\"✅ Да, перезагрузить\", \"❌ Отмена\"]]";
      bot.sendMessageWithReplyKeyboard(chat_id, "⚠️ Вы уверены, что хотите перезагрузить компьютер?", "", kb, true, false, false);
    }
    // Подменю таймера
    else if (text.indexOf("Таймер") >= 0 || text == "/timer") {
      showTimerMenu(chat_id);
    }
    else if (text.indexOf("30 мин") >= 0) {
      String res = sendTcpCommand("TIMER 1800", 900);
      bot.sendMessage(chat_id, res.length() ? "⏳ Таймер установлен: ПК выключится через 30 минут." : "🔴 Компьютер не в сети.", "");
    }
    else if (text.indexOf("1 час") >= 0) {
      String res = sendTcpCommand("TIMER 3600", 900);
      bot.sendMessage(chat_id, res.length() ? "⏳ Таймер установлен: ПК выключится через 1 час." : "🔴 Компьютер не в сети.", "");
    }
    else if (text.indexOf("2 часа") >= 0) {
      String res = sendTcpCommand("TIMER 7200", 900);
      bot.sendMessage(chat_id, res.length() ? "⏳ Таймер установлен: ПК выключится через 2 часа." : "🔴 Компьютер не в сети.", "");
    }
    else if (text.indexOf("Отменить таймер") >= 0) {
      String res = sendTcpCommand("TIMER_CANCEL", 900);
      bot.sendMessage(chat_id, res.length() ? "✅ Таймер выключения отменён." : "🔴 Компьютер не в сети.", "");
    }
    // Подменю медиа и звука
    else if (text.indexOf("Назад в медиа") >= 0 || text.indexOf("Медиа") >= 0 || text == "/media") {
      showMediaMenu(chat_id);
    }
    else if (text.indexOf("Плейлист") >= 0 || text == "/playlist") {
      showPlaylistMenu(chat_id, 1);
    }
    else if (text.indexOf("Пред. стр.") >= 0) {
      if (playlistPage > 1) playlistPage--;
      showPlaylistMenu(chat_id, playlistPage);
    }
    else if (text.indexOf("След. стр.") >= 0) {
      playlistPage++;
      showPlaylistMenu(chat_id, playlistPage);
    }
    else if (text.startsWith("🎵 ")) {
      int dot = text.indexOf('.');
      if (dot > 0) {
        String numStr = text.substring(String("🎵 ").length(), dot);
        numStr.trim();
        String cmd = "PLAY_INDEX " + numStr;
        String res = sendTcpCommand(cmd.c_str(), 2000);
        if (res.length() == 0) {
          bot.sendMessage(chat_id, "🔴 Компьютер не в сети.", "");
        } else {
          res.replace("@@", "\n");
          bot.sendMessage(chat_id, res, "");
        }
      }
    }
    else if (text.indexOf("Перемотать") >= 0 || text == "/seek") {
      waitingForSeek = true;
      String kb = "["
        "[\"⏪ -30 сек\", \"⏩ +30 сек\"],"
        "[\"⏮ В начало (0:00)\", \"❌ Отмена\"]"
      "]";
      bot.sendMessageWithReplyKeyboard(chat_id, "⏩ Введите время для перемотки (например: 1:00, 2:35, 1:10:00 или +15 / -15):", "", kb, true, false, false);
    }
    else if (text.startsWith("/seek ")) {
      String arg = text.substring(6);
      arg.trim();
      String cmd = "SEEK " + arg;
      String res = sendTcpCommand(cmd.c_str(), 3800);
      if (res.length() == 0) {
        bot.sendMessage(chat_id, "🔴 Компьютер не в сети.", "");
      } else {
        res.replace("@@", "\n");
        bot.sendMessage(chat_id, res, "");
      }
    }
    else if (text.indexOf("Включить песню") >= 0 || text == "/play") {
      waitingForSong = true;
      String kb = "[[\"❌ Отмена\"]]";
      bot.sendMessageWithReplyKeyboard(chat_id, "🎶 Напишите название песни (или исполнителя), и я включу её на YouTube:", "", kb, true, false, false);
    }
    else if (text.startsWith("/play ")) {
      String q = text.substring(6);
      q.trim();
      String cmd = "PLAY_SONG " + q;
      String res = sendTcpCommand(cmd.c_str(), 8000);
      handlePlaySongResult(chat_id, res, false);
    }
    else if (text.indexOf("Пауза") >= 0 || text.indexOf("Плей") >= 0) {
      sendMediaCommand(chat_id, "PLAY_PAUSE");
    }
    else if (text.indexOf("Пред. трек") >= 0) {
      sendMediaCommand(chat_id, "PREV_TRACK");
    }
    else if (text.indexOf("След. трек") >= 0) {
      sendMediaCommand(chat_id, "NEXT_TRACK");
    }
    else if (text.indexOf("Повтор") >= 0 || text == "/repeat") {
      sendMediaCommand(chat_id, "REPEAT");
    }
    else if (text.indexOf("Сменить вывод") >= 0) {
      sendMediaCommand(chat_id, "AUDIO_NEXT");
    }
    else if (text.indexOf("Mute") >= 0 || text == "/mute") {
      sendMediaCommand(chat_id, "MUTE");
    }
    else if (text.indexOf("Тише") >= 0) {
      sendMediaCommand(chat_id, "VOL_DOWN");
    }
    else if (text.indexOf("Громче") >= 0) {
      sendMediaCommand(chat_id, "VOL_UP");
    }
    // Подменю программ и принудительного закрытия
    else if (text.indexOf("Программы") >= 0 || text.indexOf("Обновить список") >= 0 || text == "/apps") {
      showAppsMenu(chat_id);
    }
    else if (text.startsWith("❌ ") && text.indexOf("Отмена") < 0 && text.indexOf("Отменить") < 0) {
      String appName = text.substring(String("❌ ").length());
      appName.trim();
      String cmd = "KILL " + appName;
      String res = sendTcpCommand(cmd.c_str(), 1500);
      if (res.length() == 0) {
        bot.sendMessage(chat_id, "🔴 Компьютер не в сети.", "");
      } else if (res == "OK") {
        showAppsMenu(chat_id, "✅ Программа " + appName + " принудительно закрыта.");
      } else {
        showAppsMenu(chat_id, "⚠️ Не удалось закрыть " + appName + " (или процесс защищён).");
      }
    }
    // Остальные команды
    else if (text.indexOf("Скриншот") >= 0 || text == "/screenshot") {
      String res = sendTcpCommand("SCREENSHOT", 900);
      if (res.length() == 0) {
        bot.sendMessage(chat_id, "🔴 Компьютер выключен. Скриншот недоступен.", "");
      } else {
        bot.sendMessage(chat_id, "📸 Запрос отправлен, скриншот сейчас появится в чате...", "");
      }
    }
    else if (text.indexOf("Спящий") >= 0 || text == "/sleep") {
      String res = sendTcpCommand("SLEEP", 900);
      if (res.length() == 0) {
        bot.sendMessage(chat_id, "🔴 Компьютер уже выключен.", "");
      } else {
        wasPcOnline = false;
        offlineStrikes = 0;
        bot.sendMessage(chat_id, "🌙 Компьютер переводится в спящий режим...", "");
      }
    }
    else if (text.indexOf("Погасить экраны") >= 0 || text == "/screen_off") {
      String res = sendTcpCommand("SCREEN_OFF", 900);
      if (res.length() == 0) {
        bot.sendMessage(chat_id, "🔴 Компьютер выключен.", "");
      } else {
        bot.sendMessage(chat_id, "🖥 Мониторы погашены (ПК продолжает работать).", "");
      }
    }
    else if (text.indexOf("Заблокировать") >= 0 || text == "/lock") {
      String res = sendTcpCommand("LOCK", 900);
      if (res.length() == 0) {
        bot.sendMessage(chat_id, "🔴 Компьютер выключен.", "");
      } else {
        bot.sendMessage(chat_id, "🔒 Экран компьютера заблокирован (Win + L).", "");
      }
    }
    else if (text.indexOf("RustDesk") >= 0 || text == "/rustdesk") {
      String res = sendTcpCommand("RUSTDESK", 1200);
      if (res.length() == 0) {
        bot.sendMessage(chat_id, "🔴 Компьютер выключен.", "");
      } else if (res == "OK") {
        bot.sendMessage(chat_id, "🖥 RustDesk перезапущен и готов к подключению!", "");
      } else {
        bot.sendMessage(chat_id, "❌ Не удалось запустить RustDesk на ПК.", "");
      }
    }
    else if (text.indexOf("Статус платы") >= 0 || text == "/status") {
      unsigned long upMins = millis() / 60000UL;
      unsigned long upH = upMins / 60UL;
      unsigned long upM = upMins % 60UL;
      String upStr = (upH > 0) ? (String(upH) + " ч. " + String(upM) + " мин.") : (String(upM) + " мин.");

      String statusMsg = "📡 Статус микроконтроллера ESP8266:\n\n";
      statusMsg += "📶 Сигнал Wi-Fi (RSSI): " + String(WiFi.RSSI()) + " dBm\n";
      statusMsg += "🌐 IP платы: " + WiFi.localIP().toString() + "\n";
      statusMsg += "🌐 IP компьютера: " + pcIp.toString() + "\n";
      statusMsg += "💻 Мониторинг ПК: " + String(wasPcOnline ? "ОНЛАЙН" : "ОФФЛАЙН") + "\n";
      statusMsg += "⏱ Время работы: " + upStr + "\n";
      statusMsg += "🧠 Свободная память RAM: " + String(ESP.getFreeHeap() / 1024) + " КБ\n";
      statusMsg += "⚡ MAC ПК: " + String(TARGET_MAC) + "\n\n";
      statusMsg += "Для перезагрузки самой платы отправьте: /reboot_board";
      bot.sendMessage(chat_id, statusMsg, "");
    }
    else if (text == "/reboot_board") {
      bot.sendMessage(chat_id, "🔄 Перезагрузка микроконтроллера ESP8266...", "");
      needRestart = true;
    }
  }
}

void connectWiFi() {
  Serial.print("Подключение к Wi-Fi: ");
  Serial.println(ssid);
  WiFi.mode(WIFI_STA);
  WiFi.begin(ssid, password);

  int attempts = 0;
  while (WiFi.status() != WL_CONNECTED && attempts < 30) {
    delay(500);
    Serial.print(".");
    attempts++;
  }

  if (WiFi.status() == WL_CONNECTED) {
    Serial.println("\nWi-Fi успешно подключен!");
    Serial.print("IP адрес: ");
    Serial.println(WiFi.localIP());

    udp.begin(PC_PORT);
    WOL.setRepeat(3, 100);
    WOL.calculateBroadcastAddress(WiFi.localIP(), WiFi.subnetMask());
  } else {
    Serial.println("\nНе удалось подключиться к Wi-Fi. Проверьте имя сети и пароль.");
  }
}

void setup() {
  Serial.begin(115200);
  delay(1000);
  Serial.println("\n--- Запуск High-Performance Remote Control Bot ---");

  #if defined(ESP8266)
    secured_client.setBufferSizes(1024, 512);
    configTime(0, 0, "pool.ntp.org");
  #endif

  secured_client.setInsecure();
  connectWiFi();

  // Очистка очереди сообщений при старте (защита от бутлупа)
  int oldMsgs = bot.getUpdates(bot.last_message_received + 1);
  while (oldMsgs) {
    oldMsgs = bot.getUpdates(bot.last_message_received + 1);
  }

  // Инициализируем начальный статус ПК для авто-мониторинга
  wasPcOnline = findPc();
  last_pc_watch = millis();
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("Потеряно соединение с Wi-Fi. Повторное подключение...");
    connectWiFi();
  }

  if (millis() - last_time_checked > BOT_CHECK_INTERVAL) {
    int numNewMessages = bot.getUpdates(bot.last_message_received + 1);
    while (numNewMessages) {
      handleNewMessages(numNewMessages);
      numNewMessages = bot.getUpdates(bot.last_message_received + 1);
    }
    last_time_checked = millis();
  }

  // Авто-уведомление при выключении или зависании ПК
  if (millis() - last_pc_watch > PC_WATCH_INTERVAL) {
    last_pc_watch = millis();
    if (WiFi.status() == WL_CONNECTED) {
      if (checkPcPort()) {
        wasPcOnline = true;
        offlineStrikes = 0;
      } else if (wasPcOnline) {
        offlineStrikes++;
        if (offlineStrikes >= 2) { // ~60 секунд недоступности
          wasPcOnline = false;
          offlineStrikes = 0;
          bot.sendMessage(CHAT_ID, "🔴 Компьютер выключился или потерял сеть!", "");
        }
      }
    }
  }

  if (needRestart) {
    delay(1000);
    WiFi.disconnect(true);
    delay(200);
    ESP.restart();
  }
}
