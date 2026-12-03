// Creates a short-lived token that proves a visitor is logged in to nicediamond.com,
// and carries the visitor's details so the chat can send hold requests to sales without asking.
// The chatbot checks this token with the same secret, so it only answers logged-in visitors.
//
// Setup:
//  1. Use the same long random secret as WIDGET_SHARED_SECRET on the chatbot server.
//  2. Store it in web.config under <appSettings> as InventoryChatSecret. Never put it in page code.
using System;
using System.Security.Cryptography;
using System.Text;

public static class InventoryChatToken
{
    // Basic form: login only.
    public static string Create(string secret, int minutes = 60)
    {
        return Create(secret, minutes, "", "", "", "");
    }

    // Full form: also passes the signed-in customer's details (any can be empty).
    public static string Create(string secret, int minutes, string name, string company, string email, string phone)
    {
        long exp = DateTimeOffset.UtcNow.AddMinutes(minutes).ToUnixTimeSeconds();
        var json = new StringBuilder();
        json.Append("{\"exp\":").Append(exp);
        AddField(json, "name", name);
        AddField(json, "company", company);
        AddField(json, "email", email);
        AddField(json, "phone", phone);
        json.Append("}");

        string payload = Base64Url(Encoding.UTF8.GetBytes(json.ToString()));
        using (var hmac = new HMACSHA256(Encoding.UTF8.GetBytes(secret)))
        {
            string signature = Base64Url(hmac.ComputeHash(Encoding.UTF8.GetBytes(payload)));
            return payload + "." + signature;
        }
    }

    private static void AddField(StringBuilder json, string key, string value)
    {
        if (string.IsNullOrEmpty(value)) return;
        json.Append(",\"").Append(key).Append("\":\"").Append(JsonEscape(value)).Append("\"");
    }

    private static string JsonEscape(string s)
    {
        var sb = new StringBuilder();
        foreach (char c in s)
        {
            switch (c)
            {
                case '"': sb.Append("\\\""); break;
                case '\\': sb.Append("\\\\"); break;
                case '\n': sb.Append("\\n"); break;
                case '\r': sb.Append("\\r"); break;
                case '\t': sb.Append("\\t"); break;
                default:
                    if (c < ' ') sb.Append("\\u").Append(((int)c).ToString("x4"));
                    else sb.Append(c);
                    break;
            }
        }
        return sb.ToString();
    }

    private static string Base64Url(byte[] bytes)
    {
        return Convert.ToBase64String(bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_');
    }
}
