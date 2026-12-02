// Creates a short-lived token that proves a visitor is logged in to nicediamond.com.
// The chatbot checks this token with the same secret, so it only answers logged-in visitors.
//
// Setup:
//  1. Choose a long random secret (the same one you put on the chatbot server as WIDGET_SHARED_SECRET).
//  2. Store it in web.config under <appSettings> as InventoryChatSecret. Never put it in page code.
using System;
using System.Security.Cryptography;
using System.Text;

public static class InventoryChatToken
{
    public static string Create(string secret, int minutes = 60)
    {
        long exp = DateTimeOffset.UtcNow.AddMinutes(minutes).ToUnixTimeSeconds();
        string payload = Base64Url(Encoding.UTF8.GetBytes("{\"exp\":" + exp + "}"));
        using (var hmac = new HMACSHA256(Encoding.UTF8.GetBytes(secret)))
        {
            string signature = Base64Url(hmac.ComputeHash(Encoding.UTF8.GetBytes(payload)));
            return payload + "." + signature;
        }
    }

    private static string Base64Url(byte[] bytes)
    {
        return Convert.ToBase64String(bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_');
    }
}
