# Add project specific ProGuard rules here.
-keep class com.vaisentra.mobility.rider.data.** { *; }
-keepclassmembers class * {
    @com.google.gson.annotations.SerializedName <fields>;
}

# Razorpay SDK rules
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}
-keepattributes JavascriptInterface
-keepattributes *Annotation*
-dontwarn com.razorpay.**
-keep class com.razorpay.** {*;}

# Firebase Messaging / Mapbox / OkHttp / Retrofit
-keep class com.google.firebase.messaging.** { *; }
-keep class com.mapbox.** { *; }
-dontwarn okhttp3.**
-dontwarn okio.**
-keepattributes Signature,InnerClasses,EnclosingMethod
-keepclasseswithmembers class * {
    @retrofit2.http.* <methods>;
}
-optimizations !method/inlining/*