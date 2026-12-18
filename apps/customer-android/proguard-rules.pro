# Gson / Retrofit wire DTOs.
# JSON keys are explicit in @SerializedName; keep those fields but let R8
# remove unreachable DTOs and optimize/rename fields without changing wire keys.
-keepclassmembers,allowobfuscation class * {
    @com.google.gson.annotations.SerializedName <fields>;
}
-keep class com.google.gson.reflect.TypeToken { *; }
-keep class * extends com.google.gson.reflect.TypeToken { *; }

# These two DTOs contain fields without @SerializedName.
-keep class com.vaisentra.mobility.rider.data.OtpResponse { *; }

# Persisted local JSON contracts must remain stable across app updates.
-keep class com.vaisentra.mobility.rider.data.BookingDraftState { *; }
-keep enum com.vaisentra.mobility.rider.data.PickupSource { *; }
-keep class com.vaisentra.mobility.rider.data.CheckoutSession { *; }
-keep enum com.vaisentra.mobility.rider.data.CheckoutFlowType { *; }
-keep enum com.vaisentra.mobility.rider.data.CheckoutSessionState { *; }

# Razorpay callback and JavaScript bridge integration.
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}
-keepattributes JavascriptInterface
-keepattributes *Annotation*
-dontwarn com.razorpay.**
-keep class com.razorpay.** {*;}
-keep class * implements com.razorpay.PaymentResultWithDataListener { *; }

# Retrofit generic signatures and annotated service methods.
-dontwarn okhttp3.**
-dontwarn okio.**
-keepattributes Signature,InnerClasses,EnclosingMethod
-keepclasseswithmembers class * {
    @retrofit2.http.* <methods>;
}
