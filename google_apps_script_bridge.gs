/**
 * ============================================================================
 * JUNIPER MX BNG AUDITOR — UNIFIED GOOGLE SHEETS + GMAIL WEBHOOK BRIDGE
 * ============================================================================
 * Paste into your Google Sheet (`Extensions -> Apps Script`), Save, and
 * Deploy -> Manage deployments -> Edit -> New version -> Deploy.
 * ============================================================================
 */

function doPost(e) {
  try {
    var payload = JSON.parse(e.postData.contents);
    var props = PropertiesService.getScriptProperties();

    // Optional shared-secret verification: if WEBHOOK_TOKEN is set in Apps Script
    // Project Settings -> Script Properties, require payload.token to match.
    var expectedToken = props.getProperty("WEBHOOK_TOKEN");
    if (expectedToken && payload.token !== expectedToken) {
      return ContentService.createTextOutput(
        JSON.stringify({ status: "error", message: "Invalid webhook token" })
      ).setMimeType(ContentService.MimeType.JSON);
    }

    var ss = SpreadsheetApp.getActiveSpreadsheet();
    var tabName = payload.worksheet_name || "BNG_Error_Log";
    var sheet = ss.getSheetByName(tabName) || ss.insertSheet(tabName);

    // 1. Ensure headers exist on row 1 and match the current payload.headers
    var headers = payload.headers || [];
    if (headers.length > 0) {
      if (sheet.getLastRow() === 0) {
        sheet.appendRow(headers);
      } else {
        var currentHeaders = sheet.getRange(1, 1, 1, Math.max(sheet.getLastColumn(), headers.length)).getValues()[0];
        var mismatch = currentHeaders.slice(0, headers.length).some(function(h, idx) {
          return h !== headers[idx];
        });
        if (mismatch) {
          sheet.getRange(1, 1, 1, headers.length).setValues([headers]);
        }
      }
      _styleHeaderRow(sheet, headers);
    }

    // 2. Append all interface rows in a single batch write, then style them
    var rows = payload.rows || [];
    if (rows.length > 0) {
      var startRow = sheet.getLastRow() + 1;
      var numCols = rows[0].length;
      var dataRange = sheet.getRange(startRow, 1, rows.length, numCols);
      dataRange.setValues(rows);
      _styleDataRows(sheet, startRow, rows, headers);
    }

    // 3. Send HTML ALERT Email only to a recipient pinned in Script Properties
    //    (ALERT_EMAIL_TO) so an unauthenticated caller cannot use this webhook
    //    as an open email relay to arbitrary addresses.
    var emailSent = false;
    var pinnedRecipient = props.getProperty("ALERT_EMAIL_TO");
    if (pinnedRecipient && payload.alert_html_body && payload.alert_count > 0) {
      MailApp.sendEmail({
        to: pinnedRecipient,
        subject: payload.alert_subject || ("[BNG ALERT] " + payload.alert_count + " Interface(s) Flagged"),
        body: payload.alert_plain_body || "Open HTML view to inspect flagged Juniper BNG interfaces.",
        htmlBody: payload.alert_html_body
      });
      emailSent = true;
    }

    return ContentService.createTextOutput(
      JSON.stringify({
        status: "ok",
        appended_rows: rows.length,
        email_sent: emailSent
      })
    ).setMimeType(ContentService.MimeType.JSON);

  } catch (err) {
    return ContentService.createTextOutput(
      JSON.stringify({ status: "error", message: String(err) })
    ).setMimeType(ContentService.MimeType.JSON);
  }
}

/**
 * Format Row 1 as a dark sticky header, freeze key identifier columns,
 * and attach a sheet filter if one does not exist yet.
 */
function _styleHeaderRow(sheet, headers) {
  var numCols = headers.length;
  var headerRange = sheet.getRange(1, 1, 1, numCols);
  headerRange
    .setBackground("#111827")
    .setFontColor("#FFFFFF")
    .setFontWeight("bold")
    .setFontSize(10)
    .setVerticalAlignment("middle")
    .setHorizontalAlignment("center")
    .setWrap(true);
  sheet.setRowHeight(1, 34);

  // Freeze header row + up to Interface column (first 6 cols) so scrolling
  // across 42 columns always keeps Device/Interface visible.
  sheet.setFrozenRows(1);
  if (numCols >= 6) {
    sheet.setFrozenColumns(6);
  }

  if (!sheet.getFilter()) {
    sheet.getRange(1, 1, Math.max(sheet.getLastRow(), 1), numCols).createFilter();
  }
}

/**
 * Apply zebra striping, numeric formatting, and Status Flag badge colors
 * to newly appended rows.
 */
function _styleDataRows(sheet, startRow, rows, headers) {
  var numRows = rows.length;
  var numCols = rows[0].length;
  var range = sheet.getRange(startRow, 1, numRows, numCols);

  range
    .setFontSize(10)
    .setVerticalAlignment("middle")
    .setBorder(true, true, true, true, true, true, "#E5E7EB", SpreadsheetApp.BorderStyle.SOLID);

  var statusColIdx = headers.indexOf("Status Flag");
  var rawMatchColIdx = headers.indexOf("Raw Error Match Output");

  var backgrounds = [];
  var fontColors = [];
  var fontWeights = [];

  for (var r = 0; r < numRows; r++) {
    var rowIdx = startRow + r;
    var statusVal = statusColIdx >= 0 ? String(rows[r][statusColIdx] || "") : "";
    var baseBg = (rowIdx % 2 === 0) ? "#FFFFFF" : "#F8FAFC";
    if (statusVal === "ALERT" || statusVal === "DOWN" || statusVal === "ERROR") {
      baseBg = "#FFF5F5";
    } else if (statusVal === "WARN") {
      baseBg = "#FFFBEB";
    }

    var rowBg = [];
    var rowFg = [];
    var rowFw = [];
    for (var c = 0; c < numCols; c++) {
      rowBg.push(baseBg);
      rowFg.push("#1F2937");
      rowFw.push("normal");
    }

    // Badge styling on Status Flag cell
    if (statusColIdx >= 0) {
      rowFw[statusColIdx] = "bold";
      if (statusVal === "OK") {
        rowBg[statusColIdx] = "#E6F4EA";
        rowFg[statusColIdx] = "#137333";
      } else if (statusVal === "WARN") {
        rowBg[statusColIdx] = "#FEF7E0";
        rowFg[statusColIdx] = "#B06000";
      } else if (statusVal === "ALERT") {
        rowBg[statusColIdx] = "#FCE8E6";
        rowFg[statusColIdx] = "#C5221F";
      } else if (statusVal === "DOWN") {
        rowBg[statusColIdx] = "#374151";
        rowFg[statusColIdx] = "#FFFFFF";
      } else if (statusVal === "ERROR") {
        rowBg[statusColIdx] = "#FDE8E8";
        rowFg[statusColIdx] = "#991B1B";
      }
    }

    backgrounds.push(rowBg);
    fontColors.push(rowFg);
    fontWeights.push(rowFw);
  }

  range.setBackgrounds(backgrounds);
  range.setFontColors(fontColors);
  range.setFontWeights(fontWeights);

  // Format numeric counter columns with thousand separators; keep text left-aligned
  for (var c = 0; c < numCols; c++) {
    var colRange = sheet.getRange(startRow, c + 1, numRows, 1);
    if (c >= 7 && c !== statusColIdx && c !== rawMatchColIdx) {
      colRange.setHorizontalAlignment("right").setNumberFormat("#,##0");
    } else if (c === statusColIdx) {
      colRange.setHorizontalAlignment("center");
    } else {
      colRange.setHorizontalAlignment("left");
    }
  }

  // Auto-resize columns on first batch so headers and values are readable
  if (startRow <= 2) {
    for (var col = 1; col <= numCols; col++) {
      sheet.autoResizeColumn(col);
      var w = sheet.getColumnWidth(col);
      if (w < 95) sheet.setColumnWidth(col, 95);
      if (w > 340) sheet.setColumnWidth(col, 340);
    }
  }
}
