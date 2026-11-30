# Add project specific ProGuard rules here.
-keep class com.vaisentra.mobility.rider.data.** { *; }
-keepclassmembers class * {
    @com.google.gson.annotations.SerializedName <fields>;
}
-keep class com.google.gson.reflect.TypeToken { *; }
-keep class * extends com.google.gson.reflect.TypeToken { *; }

# Razorpay SDK rules
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}
-keepattributes JavascriptInterface
-keepattributes *Annotation*
-dontwarn com.razorpay.**
-keep class com.razorpay.** {*;}
-keep class * implements com.razorpay.PaymentResultWithDataListener { *; }

# Firebase Messaging / Mapbox / OkHttp / Retrofit
-keep class com.google.firebase.messaging.** { *; }
-keep class com.mapbox.** { *; }
-dontwarn okhttp3.**
-dontwarn okio.**
-keepattributes Signature,InnerClasses,EnclosingMethod
-keepclasseswithmembers class * {
    @retrofit2.http.* <methods>;
}